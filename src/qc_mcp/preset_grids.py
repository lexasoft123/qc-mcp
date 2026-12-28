"""Non-activating Cortex Cloud layouts and a bounded cache of four-row diagrams."""
from contextlib import closing
import hashlib
import json
import sqlite3
import time

from . import catalog, cloud_session


def cloud_grid(details):
    """Only draw positioned blocks. Older name-only replies still have their text fallback."""
    blocks = details.get("blocks")
    if not isinstance(blocks, list) or not 1 <= len(blocks) <= 32:
        return None

    def port(key, row):
        ports = details.get(key)
        if isinstance(ports, list) and row < len(ports) and isinstance(ports[row], dict):
            label = ports[row].get("text") or ports[row].get("label")
            if isinstance(label, str):
                return label[:60]
        return ""

    lanes = [{"input": port("inputs", i), "output": port("outputs", i),
              "blocks": [], "splits": []} for i in range(4)]
    scene = details.get("default_scene")
    scenes = details.get("scenes")
    bypassed = None
    if (type(scene) is int and isinstance(scenes, list) and 0 <= scene < min(8, len(scenes))
            and isinstance(scenes[scene], dict)):
        flags = scenes[scene].get("bypassed")
        if isinstance(flags, list) and all(type(i) is int and 0 <= i < len(blocks) for i in flags):
            bypassed = set(flags)
            lanes[0]["scene"] = scene
    seen = set()
    # Cloud indexes bypass by the original block order, before sorting into lanes.
    for index, block in enumerate(blocks):
        if not isinstance(block, dict) or not isinstance(block.get("position"), dict):
            return None
        row, col = (block["position"].get(k) for k in ("row", "column"))
        if (type(row) is not int or not 0 <= row < 4 or type(col) is not int
                or not 0 <= col < 8 or (row, col) in seen):
            return None
        seen.add((row, col))
        model = str(block.get("model_id", ""))
        info = catalog.lookup(int(model)) if len(model) <= 10 and model.isascii() and model.isdigit() else None
        name = block.get("name")
        if not isinstance(name, str) or not name:
            name = (info or {}).get("name")
        if not name:
            return None
        item = {"slot": col, "name": name[:150], "category": (info or {}).get("category_id")}
        if bypassed is not None:
            item["bypassed"] = index in bypassed
        if item["category"] in (14, 20) or block.get("category") == "neural_capture":
            meta = block.get("metadata")
            kind = meta.get("device_type") if isinstance(meta, dict) else None
            if not isinstance(kind, str):
                kind = str(block.get("glyph", "")).removeprefix("neural_capture_")
            item["captureType"] = kind[:40]
        lanes[row]["blocks"].append(item)
    for lane in lanes:
        lane["blocks"].sort(key=lambda block: block["slot"])
    splits = details.get("split_control_points") or []
    if not isinstance(splits, list) or len(splits) > 32:
        return None
    for point in splits:
        if not isinstance(point, dict):
            return None
        row = point.get("chain")
        pair = [point.get(k, -1) for k in ("split", "mix")]
        if (type(row) is not int or not 0 <= row < 3 or
                any(type(c) is not int or not -1 <= c <= 8 for c in pair)):
            return None
        if pair != [-1, -1]:
            lanes[row]["splits"].append(pair)
    return lanes


def _path():
    return cloud_session.default_session_path().with_name("preset-grids-v1.sqlite")


def _source(serial):
    return hashlib.sha256(serial.encode()).hexdigest() if serial else "cloud"


def save(product_id, grid, revision, *, serial=""):
    """Keep only diagrams, never session data, download state or audio."""
    if not grid or (serial and not revision):
        return
    try:
        path = _path()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=0.25)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS grids (
                product TEXT, source TEXT, revision TEXT, fetched INTEGER, layout TEXT,
                PRIMARY KEY(product, source))""")
            db.execute("INSERT OR REPLACE INTO grids VALUES (?,?,?,?,?)",
                       (product_id, _source(serial), str(revision or ""), int(time.time()), json.dumps(grid)))
            db.execute("DELETE FROM grids WHERE rowid IN (SELECT rowid FROM grids ORDER BY fetched DESC, rowid DESC LIMIT -1 OFFSET 2048)")
    except (OSError, sqlite3.Error):
        pass  # The cache is optional, including on read-only or full disks.


def attach(products, *, serial=""):
    """Only return diagrams for IDs already listed by the QC or accessible Cloud page."""
    try:
        path = _path()
        if not products or not path.is_file():
            return
        with closing(sqlite3.connect(path, timeout=0.25)) as db:
            for p in products:
                rows = db.execute("""SELECT source,revision,fetched,layout FROM grids
                    WHERE product=? AND source IN (?, 'cloud') ORDER BY source='cloud'""",
                                  (p["productId"], _source(serial)))
                for source, revision, fetched, layout in rows:
                    local = source != "cloud"
                    if local and revision != str(p.get("deviceDate")):
                        continue
                    if not local and p.get("updated") and p["updated"] != revision:
                        continue
                    try:
                        grid = json.loads(layout)
                    except (ValueError, TypeError):
                        continue
                    if not isinstance(grid, list) or len(grid) != 4:
                        continue
                    if not all(isinstance(lane, dict) and isinstance(lane.get("blocks"), list)
                               and all(isinstance(b, dict) and isinstance(b.get("captureKey", ""), str)
                                       for b in lane["blocks"]) for lane in grid):
                        continue
                    p["grid"] = grid
                    p["gridSource"] = "qc" if local else "cloud"
                    if not local:
                        if revision:
                            p.setdefault("updated", revision)
                        if "scene" not in grid[0] or time.time() - fetched >= 86400:
                            p["gridStale"] = True
                    break
    except (OSError, sqlite3.Error):
        pass
