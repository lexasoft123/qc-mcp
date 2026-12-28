"""Private-input cloud sign-in helper shared by Patchbay and the terminal.

The GUI supplies credentials over stdin, never argv, environment, or log output.
Account status and selected capture metadata can be returned to the caller.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import getpass
import json
import sqlite3
import sys

from .cloud import CloudClient, CloudError
from .cloud_session import SavedLogin, SessionError
from . import cloud_session, preset_grids


def _client(*, timeout=20):
    # Friendly sign-in always uses the shared secure store, even when an old
    # shell configuration still contains a legacy plaintext session-file path.
    return CloudClient(use_environment=False, timeout=timeout)


def _cloud_state(item):
    # Search uses camelCase, individual /products/{id} responses use snake_case.
    state = item.get("downloadState", item.get("download_state"))
    result = {"downloadState": state[:60]} if isinstance(state, str) else {}
    if isinstance(item.get("updated"), str):
        result["updated"] = item["updated"][:60]
    return result


def _product_page(client, category, query, page, sort="popular", tag=""):
    size = 50 if category == "presets" else 10
    options = {}
    if category == "presets":
        options["sort"] = sort
        if sort in ("name", "author"):
            options["sort_dir"] = "ascending"
        if query.startswith("@"):
            creator, separator, hashtags = query[1:].partition("#")
            if not creator.strip():
                raise CloudError("Enter a creator name after @.")
            options["username"] = creator.strip()
            query = separator + hashtags
        if tag:
            query = f"{query} #{tag}".strip()
    result = client.search(category, query, page=page, size=size, **options)
    if not isinstance(result, dict) or not isinstance(result.get("data"), list):
        raise CloudError("Cortex Cloud returned an invalid product search response")
    products = []
    for row in result["data"][:size]:
        if not isinstance(row, dict):
            continue
        product_id = row.get("productId")
        name = row.get("name")
        if not isinstance(product_id, str) or not isinstance(name, str):
            continue
        metadata = row.get("metadata")
        metadata = metadata if isinstance(metadata, dict) else {}
        product = {"productId": product_id[:200], "name": name[:200], **_cloud_state(row)}
        for key in ("authorUsername", "description", "createdAt", "hash", "creatorType", "creatorVersion"):
            if isinstance(row.get(key), str):
                product[key] = row[key][:1500]
        for key in ("version", "instrumentType", "deviceType"):
            if isinstance(metadata.get(key), str) or type(metadata.get(key)) is int:
                product[key] = str(metadata[key])[:100]
        if type(metadata.get("gainType")) is int:
            product["gainType"] = metadata["gainType"]
        if type(row.get("downloads")) is int:
            product["downloads"] = row["downloads"]
        if isinstance(row.get("tags"), list):
            product["tags"] = [tag[:100] for tag in row["tags"][:20] if isinstance(tag, str)]
        products.append(product)
    pages = result.get("numberOfPages")
    response = {"products": products, "hasNext": type(pages) is int and page + 1 < pages}
    if category == "presets":
        preset_grids.attach(products)
        total = result.get("numberOfResults")
        if type(total) is int and total >= 0:
            response["total"] = total
    return response


def _preset_details(client, product_id):
    item = client.product(product_id)
    if not isinstance(item, dict) or item.get("type") != "preset":
        raise CloudError("Cortex Cloud did not return a preset for this product ID.")
    detail = item.get("details")
    detail = detail if isinstance(detail, dict) else {}

    def names(key, limit):
        rows = detail.get(key)
        if not isinstance(rows, list):
            return []
        return [row["name"][:150] for row in rows[:limit]
                if isinstance(row, dict) and isinstance(row.get("name"), str) and row["name"]]

    compatibility = item.get("compatibility")
    grid = preset_grids.cloud_grid(detail)
    return {
        **({"grid": grid} if grid else {}),
        "compatibility": [value[:100] for value in compatibility[:12] if isinstance(value, str)]
        if isinstance(compatibility, list) else [],
        "blocks": names("blocks", 32),
        "scenes": names("scenes", 8),
        **_cloud_state(item),
    }


def _keep_pending_preview(product_id):
    # Permanent requests are account-wide and can arrive while the QC is offline.
    # Revoke only unbound claims for this ID. Never edit a known device revision.
    try:
        for path in cloud_session.default_session_path().parent.glob("previews-*.sqlite"):
            with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=rw", uri=True)) as db, db:
                db.execute("DELETE FROM previews WHERE id=? AND stamp IS NULL", (product_id,))
    except (OSError, sqlite3.Error):
        raise CloudError("Could not clear the pending preview. Try the download again.") from None


def queue_preset(client, product_id, *, temporary=False, absent_on_qc=False, cancel=None):
    details = _preset_details(client, product_id)
    if details["compatibility"] and "quad" not in details["compatibility"]:
        raise CloudError("This preset is not compatible with Quad Cortex.")
    if temporary and details.get("downloadState") == "marked_as_download":
        return False  # Already queued by the user. Never claim it for cleanup.
    # Cloud retains "downloaded" after a local DELETE. Only the sampler checks
    # the exact ID against a fresh, verified Downloads folder before requesting it.
    state = details.get("downloadState")
    if temporary and state not in {"not_downloaded", "in_download_history"} and not (
            absent_on_qc and state == "downloaded"):
        raise CloudError("Cannot verify this preset’s download status. Try Play again.")
    if cancel is not None and cancel.is_set():
        return False
    if not temporary:
        _keep_pending_preview(product_id)
    client.queue_download(product_id)
    return True


def main(argv=None, *, client_factory=_client):
    parser = argparse.ArgumentParser(prog="qc-mcp cloud")
    parser.add_argument("action", choices=("login", "status", "logout", "forget-password", "search", "preset-details", "queue-preset"))
    parser.add_argument("--json", action="store_true", dest="json_mode",
                        help="private stdin JSON input for login; JSON status output")
    parser.add_argument("--save-password", action="store_true", help="save a successful terminal login for automatic sign-in")
    parser.add_argument("--auto-login", action="store_true", help="use a saved password if verification finds no session")
    parser.add_argument("--verify", action="store_true", help="check the saved session against Cortex Cloud")
    parser.add_argument("--category", choices=("captures", "presets"))
    parser.add_argument("--product-id", default="")
    parser.add_argument("--query", default="")
    parser.add_argument("--sort", choices=("popular", "recent", "name", "author"), default="popular")
    parser.add_argument("--tag", default="")
    parser.add_argument("--page", type=int, default=0)
    args = parser.parse_args(argv)
    if args.save_password and (args.action != "login" or args.json_mode):
        parser.error("--save-password requires interactive login")
    if args.auto_login and not (args.action == "status" and args.verify):
        parser.error("--auto-login requires status --verify")
    if args.action in {"search", "preset-details", "queue-preset"} and not args.json_mode:
        parser.error(f"{args.action} requires --json")
    if args.verify and args.action != "status":
        parser.error("--verify requires status")
    saved = SavedLogin()
    try:
        if args.action == "search":
            query = args.query.strip()
            if (not args.category or (not query and args.category != "presets")
                    or query == "@" or len(query) > 120 or args.page < 0
                    or (args.category == "captures" and args.page > 1000)
                    or len(args.tag) > 100 or any(c.isspace() or c == "#" for c in args.tag)):
                raise CloudError("Enter a Cloud search of 1 to 120 characters and a valid page.")
            result = _product_page(client_factory(), args.category, query, args.page, args.sort, args.tag)
        elif args.action == "queue-preset":
            client = client_factory()
            queue_preset(client, args.product_id)
            result = {"queued": True}
        elif args.action == "preset-details":
            result = _preset_details(client_factory(), args.product_id)
            preset_grids.save(args.product_id, result.get("grid"), result.get("updated"))
        elif args.action == "forget-password":
            with saved.locked():
                saved.clear()
            result = {"forgotten": True}
        elif args.action == "login":
            save_password = args.save_password
            if args.json_mode:
                try:
                    # Bound input from the local UI. A password never enters argv.
                    raw = sys.stdin.read(65537)
                    if len(raw) > 65536:
                        raise ValueError
                    credentials = json.loads(raw)
                    if (not isinstance(credentials, dict)
                            or not isinstance(credentials.get("email"), str)
                            or not isinstance(credentials.get("password"), str)
                            or not isinstance(credentials.get("savePassword", False), bool)
                            or len(credentials["email"]) > 320 or len(credentials["password"]) > 4096
                            or credentials.get("remember", True) is not True):
                        raise ValueError
                    email = credentials["email"].strip()
                    password = credentials["password"]
                    save_password = credentials.get("savePassword", False)
                except (ValueError, TypeError):
                    raise CloudError("Enter an email and password to sign in securely.") from None
            else:
                if not sys.stdin.isatty():
                    raise CloudError("Run qc-mcp cloud login in a terminal to enter your password privately.")
                email = input("Cortex Cloud email: ").strip()
                password = getpass.getpass("Password: ")
            if not email or not password:
                raise CloudError("Email and password are required.")
            client = client_factory()
            try:
                result = client.login(email, password, persist=True)
                if save_password and result.get("authenticated"):
                    try:
                        with saved.locked():
                            saved.save({"email": email, "password": password})
                    except SessionError:
                        result["error"] = "Signed in, but could not save the password. Check your system credential store."
            finally:
                password = ""
        else:
            client = client_factory()
            if args.action == "status":
                result = client.status(verify=True) if args.verify else client.status()
                if args.auto_login and not result.get("authenticated") and not result.get("error") and saved.path.exists():
                    with saved.locked():
                        login = saved.load()
                        if login:
                            result = client.login(login["email"], login["password"], persist=True)
            else:
                result = client.logout()
    except SessionError:
        result = {"error": "Could not access the saved password. Check your system credential store."}
    except (CloudError, EOFError, KeyboardInterrupt):
        error = sys.exc_info()[1]
        message = str(error) if isinstance(error, CloudError) else "Sign-in cancelled."
        result = {"authenticated": False, "session_persisted": False, "error": message}
        if args.action in {"search", "preset-details", "queue-preset"} and isinstance(error, CloudError) and error.status_code == 401:
            result["signInRequired"] = True
        if args.action == "preset-details" and isinstance(error, CloudError) and error.status_code == 429:
            result["rateLimited"] = True

    if args.json_mode:
        if args.action in {"login", "status", "logout"} and saved.path.exists():
            result["passwordSaved"] = True
        print(json.dumps(result))
    elif result.get("error"):
        print(result["error"], file=sys.stderr)
    elif result.get("forgotten"):
        print("Saved password removed.")
    elif result.get("authenticated"):
        account = result.get("email") or "Cortex Cloud"
        print(f"Signed in as {account}. Works with Patchbay closed.")
    else:
        print("Signed out. Run qc-mcp cloud login to sign in.")
    return 1 if result.get("error") else 0


if __name__ == "__main__":
    sys.exit(main())
