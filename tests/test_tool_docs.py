"""Offline checks that the MCP is self-describing (no device needed).

A client that never opens this repo sees only two things: the server's
`instructions` and the tool docstrings. These tests keep that surface honest —
in particular, that a version-gated capability can't be advertised without a
tool behind it, which is how `midi_clock_readout` once shipped as a promise.
"""
import asyncio
import os
from pathlib import Path
import re
import sys

from pydantic import TypeAdapter, ValidationError

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from qc_mcp import protocol as P    # noqa: E402
from qc_mcp import server as S      # noqa: E402

TOOLS = {t.name: t for t in asyncio.run(S.mcp.list_tools())}
DOCS = " ".join((t.description or "") for t in TOOLS.values())


def test_readme_lists_registered_tools():
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    section = readme.split("## MCP tools", 1)[1].split("\n#", 1)[0]
    names = {name for row in section.splitlines() if row.startswith("|")
             for name in re.findall(r"`(\w+)`", row.split("|")[1])}
    assert names == TOOLS.keys(), f"missing: {TOOLS.keys() - names}, obsolete: {names - TOOLS.keys()}"


def test_every_tool_is_documented():
    thin = [name for name, t in TOOLS.items() if len((t.description or "").split()) < 8]
    assert not thin, f"tools with no usable description: {thin}"


def test_write_tools_say_so():
    """A caller must be able to tell a read from a write before calling it."""
    writes = ["add_block", "remove_block", "move_block", "clear_grid", "set_parameter", "set_semitones",
              "set_input_gate", "set_lane_output_scenes", "set_splitter_balance", "level_scenes",
              "save_preset_as", "recall_preset", "assign_stomp", "unassign_stomp",
              "load_device_preset", "save_device_preset", "delete_device_preset",
              "load_settings_preset", "set_io_port"]
    missing = [w for w in writes
               if "WRITE" not in (TOOLS[w].description or "").upper()]
    assert not missing, f"write tools not marked WRITE: {missing}"


def test_every_gated_feature_has_a_tool():
    """No capability advertised by device_info without something using it."""
    users = {
        "model_presets": ("list_device_presets", "load_device_preset",
                          "save_device_preset", "delete_device_preset",
                          "list_settings_presets", "load_settings_preset"),
        "dual_footswitch": ("assign_stomp",),
        "favorites_by_type": ("list_favorites",),
        "midi_clock_readout": ("get_tempo",),
        "midi_settings": ("get_midi_settings", "set_midi_settings"),
        "relative_cc": ("set_preset_midi_out",),
        "grid_midi": ("midi_control",),
        "menu_shortcuts": ("main_menu",),
    }
    assert set(users) == set(P.FEATURES), (
        f"FEATURES changed — every gated capability needs a tool: "
        f"{set(P.FEATURES) ^ set(users)}")
    for feature, tools in users.items():
        present = [t for t in tools if t in TOOLS]
        assert present, f"{feature} is advertised but no tool implements it"


def test_destructive_global_writes_are_flagged():
    """Global settings survive a preset reload — callers must be warned."""
    for name in ("load_settings_preset", "set_io_port"):
        text = (TOOLS[name].description or "").lower()
        assert "global" in text or "hardware" in text, \
            f"{name} does not say it changes global/hardware state"
    assert "confirm" in (TOOLS["load_settings_preset"].description or "").lower()


def test_instructions_cover_the_safety_rules():
    text = (S.mcp.instructions or "").lower()
    for rule in ("slot safety", "list_empty_slots", "verify", "confirm"):
        assert rule in text, f"instructions never mention {rule!r}"


def test_cloud_tools_are_registered_and_distinguish_cloud_from_device():
    names = ("cloud_login", "cloud_logout", "cloud_status", "cloud_search_presets",
             "cloud_search_captures", "cloud_search_users", "cloud_get_profile",
             "cloud_get_product", "cloud_my_captures", "cloud_my_presets", "cloud_my_irs", "cloud_home",
             "cloud_feed", "cloud_people", "cloud_publish_preset", "cloud_upload_ir", "cloud_queue_download",
             "cloud_update_capture", "cloud_publish_capture", "cloud_delete_capture",
             "cloud_follow_user")
    assert all(name in TOOLS for name in names)
    for name in ("cloud_login", "cloud_logout", "cloud_queue_download",
                 "cloud_update_capture", "cloud_publish_capture",
                 "cloud_delete_capture", "cloud_follow_user",
                 "cloud_publish_preset", "cloud_upload_ir"):
        assert "WRITE" in TOOLS[name].description.upper(), name
    assert "does not prove" in TOOLS["cloud_queue_download"].description
    assert "confirm" in TOOLS["cloud_delete_capture"].description


def test_cloud_delete_requires_confirmation_without_connecting():
    from qc_mcp import cloud_tools
    # No client (and thus no HTTP or USB access) should be needed for this guard.
    old = cloud_tools._client
    try:
        cloud_tools._client = object()
        tool = S.mcp._tool_manager.get_tool("cloud_delete_capture")
        result = tool.fn("some-id")
        assert "confirm=True" in result["error"]
    finally:
        cloud_tools._client = old


def test_cloud_login_uses_environment_without_returning_credentials():
    from unittest.mock import patch
    from qc_mcp import cloud_tools

    class Client:
        def login(self, email, password, persist=False):
            assert (email, password, persist) == ("test@example.com", "private", True)
            return {"authenticated": True}

    with patch.object(cloud_tools, "_client", Client()), patch.dict(
            os.environ, {"QC_CLOUD_EMAIL": "test@example.com", "QC_CLOUD_PASSWORD": "private"}):
        result = S.mcp._tool_manager.get_tool("cloud_login").fn()
        assert result == {"authenticated": True}


def test_cloud_login_restores_saved_session_without_requesting_password():
    from unittest.mock import patch
    from qc_mcp import cloud_tools

    class Client:
        def status(self):
            return {"authenticated": True, "session_persisted": True}

    with patch.object(cloud_tools, "_client", Client()), patch.dict(os.environ, {}, clear=True):
        result = S.mcp._tool_manager.get_tool("cloud_login").fn()
        assert result == {"authenticated": True, "session_persisted": True}


def test_tool_errors_reach_clients_without_exposing_internal_details():
    from unittest.mock import patch

    def failure(name, **args):
        try:
            asyncio.run(S.mcp.call_tool(name, args))
        except S.ToolError as exc:
            return str(exc)
        raise AssertionError(f"{name} unexpectedly succeeded")

    with patch.object(S, "_conn") as connect:
        connect.return_value.save_verified.side_effect = S.QCError("slot is occupied; use overwrite=True")
        assert "use overwrite=True" in failure("save_preset")
        connect.side_effect = S.backend.BridgeError("no qc-mcp daemon at test.sock")
        assert "no qc-mcp daemon" in failure("get_current_preset")
        connect.side_effect = OSError("private path")
        assert "private path" not in failure("get_current_preset")
        assert "unresolved skew" in failure("set_parameter", row=0, column=0, param_index=13,
                                            display_value=1.0, device_hash=18007)
    assert "Row must be 0..3" in failure("predict_preset_resources", spec={"chains": [{"row": 9}]})


def test_optional_arguments_accept_null():
    """A schema that offers null as the default must also validate it."""
    rejected = []
    for tool in S.mcp._tool_manager.list_tools():
        for name, spec in tool.parameters.get("properties", {}).items():
            if "default" in spec and spec["default"] is None:
                field = tool.fn_metadata.arg_model.model_fields[name]
                try:
                    TypeAdapter(field.annotation).validate_python(None)
                except ValidationError:
                    rejected.append(f"{tool.name}.{name}")
    assert not rejected, f"default is null, but null is refused: {rejected}"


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
