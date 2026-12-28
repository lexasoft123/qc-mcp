"""Private sign-in entry points work without Electron, a device, or an account."""
import io
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from qc_mcp import cloud_auth, cloud_session
from qc_mcp.cloud import CloudError


class Client:
    def login(self, email, password, persist=False):
        assert (email, password, persist) == ("person@example.com", "private-password", True)
        return {"authenticated": True, "session_persisted": True, "email": email}

    def status(self):
        return {"authenticated": True, "session_persisted": True, "email": "person@example.com"}

    def logout(self):
        return {"authenticated": False, "session_persisted": False}


def invoke(args, stdin="", factory=Client):
    output, errors = io.StringIO(), io.StringIO()
    with patch("sys.stdin", io.StringIO(stdin)), patch("sys.stdout", output), patch("sys.stderr", errors):
        code = cloud_auth.main(args, client_factory=factory)
    return code, output.getvalue(), errors.getvalue()


def test_json_login_uses_private_stdin_and_reports_only_account_status():
    code, output, errors = invoke(["login", "--json"], json.dumps({
        "email": " person@example.com ", "password": "private-password", "remember": True}))
    assert code == 0 and not errors
    assert json.loads(output)["email"] == "person@example.com"
    assert "private-password" not in output


def test_terminal_login_hides_password_and_never_accepts_a_password_argument():
    with patch("sys.stdin.isatty", return_value=True), patch("builtins.input", return_value="person@example.com"), \
            patch("getpass.getpass", return_value="private-password") as prompt, patch("sys.stdout", io.StringIO()) as output:
        assert cloud_auth.main(["login"], client_factory=Client) == 0
        prompt.assert_called_once()
        assert "private-password" not in output.getvalue()
    assert invoke(["login"])[0] == 1  # cannot fall back to an echoing redirected prompt


def test_bad_private_input_is_rejected_without_login_or_reflecting_secrets():
    def unexpected():
        raise AssertionError("must not construct client for malformed input")
    for value in ("not-json private-password", "[]", json.dumps({"email": "person", "password": "private-password", "remember": False}),
                  json.dumps({"email": "person", "password": 42}), "x" * 65537):
        code, output, _ = invoke(["login", "--json"], value, unexpected)
        assert code == 1 and "error" in json.loads(output)
        assert "private-password" not in output


def test_status_and_logout_have_no_patchbay_dependency():
    code, output, _ = invoke(["status", "--json"])
    assert code == 0 and json.loads(output)["authenticated"]
    code, output, _ = invoke(["logout", "--json"])
    assert code == 0 and not json.loads(output)["authenticated"]


def test_verified_status_preserves_session_when_cloud_is_unavailable():
    class OfflineClient:
        def status(self, *, verify=False):
            assert verify
            return {"authenticated": True, "session_persisted": True, "error": "Cloud unavailable"}

    with tempfile.TemporaryDirectory() as tmp, patch.object(
            cloud_session, "default_session_path", return_value=Path(tmp) / "session"):
        code, output, _ = invoke(["status", "--json", "--verify"], factory=OfflineClient)
    assert code == 1 and json.loads(output) == {
        "authenticated": True, "session_persisted": True, "error": "Cloud unavailable"}


def test_product_commands_identify_when_sign_in_is_required():
    for status_code in (401, 403, 500, None):
        class FailingClient:
            def search(self, *args, **kwargs):
                raise CloudError("Cloud request failed", status_code=status_code)

            product = search

        for args in (["search", "--category=captures", "--query=clean"],
                     ["preset-details", "--product-id=preset-id"]):
            code, output, _ = invoke([*args, "--json"], factory=FailingClient)
            assert code == 1
            result = json.loads(output)
            assert result["error"] == "Cloud request failed"
            assert result.get("signInRequired", False) == (status_code == 401)


def test_credential_store_error_returns_actionable_json_without_traceback():
    def unavailable():
        raise CloudError("Unlock the operating system credential store and try again.")
    code, output, errors = invoke(["status", "--json"], factory=unavailable)
    assert code == 1 and "Unlock" in json.loads(output)["error"] and not errors
    assert "Traceback" not in output


def test_main_cli_routes_cloud_before_opening_device_or_mcp_stdio():
    from qc_mcp import server
    with patch.object(cloud_auth, "main", return_value=0) as helper, \
            patch.object(server.mcp, "run", side_effect=AssertionError("must not run MCP")):
        assert server.main(["cloud", "status", "--json"]) == 0
        helper.assert_called_once_with(["status", "--json"])


def test_capture_search_returns_requested_page_and_display_metadata():
    class SearchClient:
        def search(self, category, query, page, size):
            assert (category, query, page, size) == ("captures", "-AC30", 1, 10)
            return {"numberOfPages": 3, "data": [{
                "productId": "capture-id", "name": "AC30", "authorUsername": "author",
                "description": "Recorded with an e609", "tags": ["clean"],
                "downloads": 0, "metadata": {"version": 2, "deviceType": "amp_combo", "gainType": 4},
                "unlistedField": "not for the UI",
            }, {"productId": "incomplete"}]}

    code, output, errors = invoke(["search", "--json", "--category=captures", "--query=-AC30", "--page=1"],
                                  factory=SearchClient)
    assert code == 0 and not errors
    assert json.loads(output) == {"hasNext": True, "products": [{
        "productId": "capture-id", "name": "AC30", "authorUsername": "author",
        "description": "Recorded with an e609", "tags": ["clean"], "downloads": 0,
        "version": "2", "deviceType": "amp_combo", "gainType": 4,
    }]}


def test_invalid_capture_query_does_not_call_the_cloud_client():
    def unexpected():
        raise AssertionError("must not construct client for an invalid search")
    for args in (["--query= "], ["--query=clean", "--page=-1"]):
        code, output, _ = invoke(["search", "--json", "--category=captures", *args], factory=unexpected)
        assert code == 1 and json.loads(output)["error"]


def test_preset_search_and_details_show_compatibility_blocks_and_named_scenes():
    class PresetClient:
        def search(self, category, query, page, size, sort):
            assert (category, query, page, size, sort) == ("presets", "AC30", 0, 50, "popular")
            return {"numberOfPages": 1, "data": [{"productId": "preset-id", "name": "AC30",
                                                  "creatorType": "quad", "creatorVersion": "3.1.0",
                                                  "updated": "2026-01-01", "downloadState": "downloaded"}]}

        def product(self, product_id):
            assert product_id == "preset-id"
            return {"type": "preset", "compatibility": ["quad", "native"],
                    "details": {"blocks": [{"name": "UK C30 TopBoost"}],
                                "scenes": [{"name": "Clean"}, {"label": "B"}]}}

    code, output, _ = invoke(["search", "--json", "--category=presets", "--query=AC30"],
                             factory=PresetClient)
    assert code == 0
    row = json.loads(output)["products"][0]
    assert (row["creatorVersion"], row["updated"], row["downloadState"]) == ("3.1.0", "2026-01-01", "downloaded")
    code, output, _ = invoke(["preset-details", "--json", "--product-id=preset-id"],
                             factory=PresetClient)
    assert code == 0 and json.loads(output) == {
        "compatibility": ["quad", "native"], "blocks": ["UK C30 TopBoost"], "scenes": ["Clean"],
    }


def test_preset_grid_preserves_positions_and_partial_splits():
    from qc_mcp import preset_grids
    details = {
        "inputs": [{"text": "Input 1"}], "outputs": [{"text": "Row 3"}],
        "blocks": [{"name": "Gate", "model_id": "16001", "position": {"row": 3, "column": 7}},
                   {"name": "Drive", "model_id": "6", "position": {"row": 0, "column": 2}}],
        "split_control_points": [{"chain": 0, "split": 0}, {"chain": 2, "mix": 6}],
    }
    lanes = preset_grids.cloud_grid(details)
    assert len(lanes) == 4 and lanes[1]["blocks"] == []
    assert lanes[0]["input"] == "Input 1" and lanes[0]["output"] == "Row 3"
    assert lanes[3]["blocks"] == [{"name": "Gate", "slot": 7, "category": 16}]
    assert lanes[0]["splits"] == [[0, -1]] and lanes[2]["splits"] == [[-1, 6]]
    for bad in [{"row": -1, "column": 0}, {"row": 1, "column": 8}, None, {"row": 0, "column": 2}]:
        details["blocks"][0]["position"] = bad
        assert preset_grids.cloud_grid(details) is None


def test_cloud_grid_uses_original_block_indices_for_the_default_scene():
    from qc_mcp import preset_grids
    details = {
        "default_scene": 1, "scenes": [{"bypassed": [1]}, {"bypassed": [0]}],
        "blocks": [{"name": "Tube", "model_id": "14000", "metadata": {"device_type": "pedal"},
                    "position": {"row": 2, "column": 3}},
                   {"name": "Gate", "model_id": "16001", "position": {"row": 0, "column": 0}}],
    }
    lanes = preset_grids.cloud_grid(details)
    assert lanes[0]["scene"] == 1 and not lanes[0]["blocks"][0]["bypassed"]
    tube = lanes[2]["blocks"][0]
    assert tube["bypassed"] and tube["captureType"] == "pedal"
    for bad in ([True], [2], [-1], None):
        details["scenes"][1]["bypassed"] = bad
        lanes = preset_grids.cloud_grid(details)
        assert "scene" not in lanes[0] and "bypassed" not in lanes[2]["blocks"][0]


def test_cached_grids_are_scoped_by_revision_and_device():
    from qc_mcp import preset_grids
    with tempfile.TemporaryDirectory() as root, patch.object(cloud_session, "default_session_path",
                                                           return_value=Path(root) / "session"):
        def read(device, **fields):
            product = dict(productId="item", **fields)
            preset_grids.attach([product], serial=device)
            return product

        cloud = preset_grids.cloud_grid({"blocks": [{"name": "Amp", "position": {"row": 1, "column": 1}}]})
        local = preset_grids.cloud_grid({"blocks": [{"name": "EQ", "position": {"row": 2, "column": 4}}]})
        preset_grids.save("item", cloud, "2026-01-01")
        preset_grids.save("item", local, 123, serial="first")
        assert read("first", deviceDate=123)["grid"] == local
        assert read("second", deviceDate=123)["grid"] == cloud
        assert read("first", deviceDate=124)["gridSource"] == "cloud"
        assert "grid" not in read("", updated="2026-01-02")
        with patch.object(preset_grids.time, "time", return_value=4102444800):
            assert read("")["gridStale"]
        preset_grids._path().write_bytes(b"corrupt")
        assert "grid" not in read("")
        preset_grids.save("item", cloud, "2026-01-01")


def test_live_product_state_spelling_and_temporary_download_guard():
    from unittest.mock import Mock
    client = Mock()
    item = {"type": "preset", "compatibility": ["quad"], "download_state": "not_downloaded"}
    client.product.return_value = item
    assert cloud_auth._preset_details(client, "new")["downloadState"] == "not_downloaded"
    cloud_auth.queue_preset(client, "new", temporary=True)
    item["download_state"] = "downloaded"
    try:
        cloud_auth.queue_preset(client, "old", temporary=True)
    except CloudError:
        pass
    else:
        raise AssertionError("existing download was queued")
    client.queue_download.assert_called_once_with("new")


def test_permanent_request_only_releases_matching_pending_claims():
    import sqlite3
    with tempfile.TemporaryDirectory() as tmp, patch.object(
            cloud_session, "default_session_path", return_value=Path(tmp)/"session"):
        for device, stamp in (("one", None), ("two", 123)):
            db = sqlite3.connect(Path(tmp)/f"previews-{device}.sqlite")
            try:
                db.execute("CREATE TABLE previews (id TEXT PRIMARY KEY, stamp INTEGER)")
                db.executemany("INSERT INTO previews VALUES (?, ?)", [("requested", stamp), ("other", None)])
                db.commit()
                cloud_auth._keep_pending_preview("requested")
                remaining = {row[0] for row in db.execute("SELECT id FROM previews")}
                assert remaining == ({"requested", "other"} if stamp else {"other"})
            finally:
                db.close()


def test_preset_catalog_sort_tag_and_total():
    class Catalog:
        def search(self, category, query, **options):
            assert (category, query) == ("presets", "#clean")
            assert options == dict(username="artist", page=1001, size=50, sort="name", sort_dir="ascending")
            return {"numberOfResults": 50101, "numberOfPages": 1003,
                    "data": [{"productId": str(i), "name": str(i)} for i in range(50)]}

    for filters in (["--query=@artist", "--tag=clean"], ["--query=@artist #clean"]):
        code, output, _ = invoke(["search", "--json", "--category=presets", *filters,
                                  "--page=1001", "--sort=name"], factory=Catalog)
        result = json.loads(output)
        assert not code and result["total"] == 50101 and result["hasNext"]
        assert len(result["products"]) == 50


def test_sampler_browse_and_queue_only_compatible_presets():
    calls = []

    class Presets:
        def search(self, category, query, page, size, **kwargs):
            calls.append((category, query, kwargs))
            return {"data": []}

        def product(self, key):
            return {"type": "capture" if key == "capture" else "preset", "compatibility": [key]}

        def queue_download(self, key):
            calls.append(key)

    for query in ("", "@player"):
        code, _, _ = invoke(["search", "--json", "--category=presets", "--query=" + query], factory=Presets)
        assert not code
    with tempfile.TemporaryDirectory() as tmp, patch.object(
            cloud_auth.cloud_session, "default_session_path", return_value=Path(tmp)/"session"):
        for key in ("capture", "nano", "quad"):
            code, _, _ = invoke(["queue-preset", "--json", "--product-id=" + key], factory=Presets)
            assert (code == 0) == (key == "quad")
    assert calls == [("presets", "", {"sort": "popular"}), ("presets", "", {"username": "player", "sort": "popular"}), "quad"]


def test_saved_password_requires_consent_and_success_and_never_leaves_backend():
    from unittest.mock import Mock

    class Missing(Client):
        def status(self, verify=False):
            return {"authenticated": False, "session_persisted": False}

    class Wrong(Missing):
        def login(self, *args, **kwargs):
            raise CloudError("Sign-in rejected.")

    data = {"email": "person@example.com", "password": "private-password"}
    keys = {}
    vault = Mock()
    vault.get_password.side_effect = lambda service, account: keys.get(service)
    vault.set_password.side_effect = lambda service, account, key: keys.update({service: key})
    vault.delete_password.side_effect = lambda service, account: keys.pop(service)
    resume = ["status", "--json", "--verify", "--auto-login"]
    with tempfile.TemporaryDirectory() as tmp, \
            patch.object(cloud_session, "default_session_path", return_value=Path(tmp) / "session.enc"), \
            patch.object(cloud_session, "_native_backend", return_value=vault):
        saved = cloud_session.SavedLogin()
        assert invoke(["login", "--json"], json.dumps(data))[0] == 0
        assert not saved.path.exists() and not keys
        data["savePassword"] = "true"
        assert invoke(["login", "--json"], json.dumps(data))[0] == 1
        data["savePassword"] = True
        assert invoke(["login", "--json"], json.dumps(data), Wrong)[0] == 1
        assert not saved.path.exists() and not keys
        code, output, errors = invoke(["login", "--json"], json.dumps(data))
        assert not code and json.loads(output)["passwordSaved"] and not errors
        assert set(keys) == {saved.service} and saved.service != cloud_session.SERVICE
        assert "private-password" not in repr(keys) + output
        assert all(b"private-password" not in path.read_bytes() for path in Path(tmp).iterdir())
        assert not json.loads(invoke(["status", "--json"], factory=Missing)[1])["authenticated"]
        assert not vault.delete_password.called
        code, output, errors = invoke(resume, factory=Missing)
        assert not code and json.loads(output)["authenticated"]
        assert "private-password" not in output + errors
        assert invoke(resume, factory=Wrong)[0] == 1
        assert saved.path.exists()
        session = cloud_session.SecureSessionStore()
        session.save({"access_token": "fixture"})
        session.clear()
        assert saved.path.exists() and saved.service in keys
        session.save({"access_token": "fixture"})
        vault.get_password.side_effect = RuntimeError("private-password")
        code, output, errors = invoke(resume, factory=Missing)
        assert code and "private-password" not in output + errors
        code, output, errors = invoke(["login", "--json"], json.dumps(data))
        assert code and json.loads(output)["authenticated"] and "private-password" not in output + errors
        vault.get_password.side_effect = lambda service, account: keys.get(service)
        assert invoke(["forget-password", "--json"])[0] == 0
        assert saved.service not in keys and not saved.path.exists()
        assert session.load() == {"access_token": "fixture"}
        assert not json.loads(invoke(resume, factory=Missing)[1])["authenticated"]
        with patch("sys.stdin", io.StringIO()) as terminal:
            terminal.isatty = lambda: True
            with patch("builtins.input", return_value=data["email"]), patch("getpass.getpass", return_value=data["password"]), \
                    patch("sys.stdout", io.StringIO()) as output:
                assert cloud_auth.main(["login", "--save-password"], client_factory=Client) == 0
                assert data["password"] not in output.getvalue()
        assert "Signed in as" in invoke(["status", "--verify", "--auto-login"], factory=Missing)[1]
        assert "removed" in invoke(["forget-password"])[1]
        assert not saved.path.exists()


def test_native_stores_only_and_no_password_retry_for_valid_or_offline_session():
    from unittest.mock import Mock
    for system, module, name in (("darwin", "macOS", "Keyring"), ("win32", "Windows", "WinVaultKeyring"),
                                 ("linux", "SecretService", "Keyring")):
        backend = Mock(priority=1)
        module_stub = Mock(**{name: lambda: backend})
        with patch.object(sys, "platform", system), patch.dict(sys.modules, {"keyring.backends." + module: module_stub}):
            assert cloud_session._native_backend() is backend
            backend.priority = 0
            try:
                cloud_session._native_backend()
                raise AssertionError("insecure fallback")
            except cloud_session.SessionError:
                pass
    with patch.object(cloud_auth, "SavedLogin") as store:
        store.return_value.path.exists.return_value = True
        for status in ({"authenticated": True}, {"authenticated": False, "error": "offline"}):
            client = Mock()
            client.status.return_value = status
            invoke(["status", "--verify", "--json", "--auto-login"], factory=lambda: client)
            client.login.assert_not_called()
        store.return_value.load.assert_not_called()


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
