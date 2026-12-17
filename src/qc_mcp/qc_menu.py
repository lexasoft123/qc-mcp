"""CorOS 4.2 main menu via the QC's own RemoteControl graphics tree."""
import json
import time

from . import protocol as P
from .midi import require_42
from .transport import QCError


def _walk(node):
    yield node
    for child in node.get("children", []):
        yield from _walk(child)


def _tree(qc, *, removing=None):
    req = P.message_class("RemoteControl")(action=P.ACTION["READ"], request_id=qc.next_request_id())
    req.graphics_tree.SetInParent()
    reply = qc.request("RemoteControl", req, timeout_ms=7000, strict=True)[1]
    if not reply or not reply.graphics_tree.payload:
        raise QCError("No QC menu readback")
    children = json.loads(reply.graphics_tree.payload)["children"]
    if removing:
        if [n["name"] for n in children] == ["zenUI::GridSettingsDialog", "zenUI::MessageDialog"]:
            state = _state(list(_walk(children[0])))
            if state["category"] == "Pinned" and removing in state["items"]:
                return list(_walk(children[1]))
        raise QCError("No matching shortcut removal prompt")
    if len(children) != 1:
        raise QCError("Close overlays on the QC before operating the menu")
    return list(_walk(children[0]))


def _one(nodes, **attrs):
    hits = [n for n in nodes if all(n.get(k) == v for k, v in attrs.items())]
    if len(hits) != 1:
        raise QCError(f"No unique control {attrs} on the QC")
    return hits[0]


def _tap(qc, node, hold=False):
    b = node["bounds"]
    x, y = b["x"] + b["width"]/2, b["y"] + b["height"]/2
    if not (0 < x < 800 and 0 < y < 480 and min(b["width"], b["height"]) > 0):
        raise QCError("Menu control outside the QC screen")
    def touch(kind):
        qc.send("RemoteControl", P.message_class("RemoteControl")(
            action=P.ACTION["UPDATE"], request_id=qc.next_request_id(),
            mouse=dict(x=x, y=y, type=kind)))
    if hold:
        touch("PRESS")
        try:
            time.sleep(1.15)
        finally:
            touch("RELEASE")
    else:
        touch("TAP")
    time.sleep(.45)


def _menu(qc):
    nodes = _tree(qc)
    if nodes[0].get("customName") != "GridSettingsDialog":
        raise QCError("QC is not displaying the main menu")
    return nodes


def _state(nodes):
    tabs = [n for n in nodes if n["name"] == "zenUI::TableCell"]
    selected = _one(tabs, image="icons/16/foreward.png")
    return {"category": next(n["text"] for n in _walk(selected) if n.get("text")),
            "categories": [n["text"] for tab in tabs for n in _walk(tab) if n.get("text")],
            "items": [n["text"] for n in nodes if n["name"] == "zenUI::GridButton"]}


def _select(qc, category):
    nodes = _menu(qc)
    state = _state(nodes)
    if category and category != state["category"]:
        if category not in state["categories"]:
            raise QCError(f"Unavailable menu category {category}")
        _tap(qc, _one(nodes, text=category))
        nodes = _menu(qc)
        if _state(nodes)["category"] != category:
            raise QCError("QC did not confirm the requested menu category")
    return nodes


def main_menu(qc, category=None, item=None, pinned=None, remember=False):
    require_42(qc)
    if bool(item) != (pinned is not None) or (item and not category):
        raise QCError("Pin edits require a category, item and pinned flag")
    with qc._io_lock:
        nodes = _tree(qc)
        opened = nodes[0].get("customName") != "GridSettingsDialog"
        if opened:
            _one(nodes, name="zenUI::NavMenuBlock")
            _tap(qc, _one(nodes, image="icons/24/presetMenu.png"))
        original = _state(_menu(qc))["category"]
        try:
            nodes = _select(qc, category)
            state = _state(nodes)
            if not item:
                return state
            if pinned == (category == "Pinned"):
                raise QCError("Pin from the source category and remove from Pinned")
            _one(nodes, name="zenUI::GridButton", text=item)
            previous = (_state(_select(qc, "Pinned"))["items"]
                        if "Pinned" in state["categories"] else [])
            if (item in previous) == pinned:
                return {"changed": False, "pinned": previous}
            if pinned and len(previous) >= 9:
                raise QCError("All nine shortcuts are occupied")
            button = _one(_select(qc, category), name="zenUI::GridButton", text=item)
            _tap(qc, button, hold=True)
            if not pinned:
                # The only confirmation accepted is a shortcut removal.
                prompt = _tree(qc, removing=item)
                _one(prompt, text="CANCEL", name="zenUI::Button")
                _tap(qc, _one(prompt, text="REMOVE", name="zenUI::Button"))
            current = (_state(_select(qc, "Pinned"))["items"]
                       if "Pinned" in _state(_menu(qc))["categories"] else [])
            expected = previous + [item] if pinned else [x for x in previous if x != item]
            if sorted(current) != sorted(expected):
                raise QCError("QC shortcut readback differed from the request")
            return {"changed": True, "previous": previous, "pinned": current}
        finally:
            nodes = _menu(qc)
            restore = category if remember and category else original
            if restore in _state(nodes)["categories"]:
                nodes = _select(qc, restore)
            if opened:
                _tap(qc, _one(nodes, image="icons/24/close.png"))
