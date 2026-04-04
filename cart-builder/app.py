"""
app.py — Cart Builder GUI backend
Flask server for drag-and-drop brain cart building.
"""
import os
import uuid
import json
import time
import requests
from pathlib import Path
from flask import Flask, request, jsonify, render_template

from parsers import parse_file, chunk_texts
from builder import build_cart_async, get_state, search_cart

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024  # 100 MB

UPLOAD_DIR = Path(__file__).parent / "uploads"
BUILD_DIR = Path(__file__).parent / "built_carts"
UPLOAD_DIR.mkdir(exist_ok=True)
BUILD_DIR.mkdir(exist_ok=True)

# Cart folder paths to scan
SETTINGS_FILE = Path(__file__).parent / "settings.json"

def load_cart_folders() -> list[str]:
    default = str(BUILD_DIR.resolve())
    folders = [default]
    if SETTINGS_FILE.exists():
        try:
            with open(SETTINGS_FILE) as f:
                folders = json.load(f).get("cart_folders", [])
        except Exception:
            pass
    # Always ensure built_carts is present
    if default not in folders:
        folders.insert(0, default)
    return folders

def save_cart_folders(folders: list[str]):
    settings = {}
    if SETTINGS_FILE.exists():
        try:
            with open(SETTINGS_FILE) as f:
                settings = json.load(f)
        except Exception:
            pass
    settings["cart_folders"] = folders
    with open(SETTINGS_FILE, "w") as f:
        json.dump(settings, f, indent=2)

# In-memory file registry
files_db: dict[str, dict] = {}  # file_id -> file info
chunks_db: list[dict] = []  # all chunks ready for building


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/upload", methods=["POST"])
def upload():
    uploaded = request.files.getlist("files[]")
    if not uploaded:
        return jsonify({"error": "No files provided"}), 400

    results = []
    for f in uploaded:
        file_id = uuid.uuid4().hex[:8]
        safe_name = f.filename or "unknown"
        save_path = UPLOAD_DIR / f"{file_id}_{safe_name}"
        f.save(str(save_path))

        # Parse
        sections = parse_file(save_path)
        chunks = chunk_texts(sections)
        preview = chunks[0]["text"][:200] if chunks else ""

        info = {
            "id": file_id,
            "name": safe_name,
            "type": save_path.suffix.lstrip(".").lower(),
            "size": os.path.getsize(save_path),
            "chunks": len(chunks),
            "chars": sum(len(c["text"]) for c in chunks),
            "preview": preview,
            "owner": "",
            "description": "",
            "tags": [],
            "path": str(save_path),
            "parsed_chunks": chunks,
        }
        files_db[file_id] = info
        results.append({k: v for k, v in info.items() if k not in ("path", "parsed_chunks")})

    return jsonify({"files": results})


@app.route("/files", methods=["GET"])
def list_files():
    results = []
    for info in files_db.values():
        results.append({k: v for k, v in info.items() if k not in ("path", "parsed_chunks")})
    return jsonify({"files": results})


@app.route("/metadata", methods=["POST"])
def set_metadata():
    data = request.json
    file_id = data.get("file_id")
    if file_id not in files_db:
        return jsonify({"error": "File not found"}), 404
    if "owner" in data:
        files_db[file_id]["owner"] = data["owner"]
    if "description" in data:
        files_db[file_id]["description"] = data["description"]
    if "tags" in data:
        files_db[file_id]["tags"] = data["tags"]

    # Persist metadata to sidecar JSON (survives restart + reload)
    _save_metadata_sidecar()
    return jsonify({"ok": True})


def _metadata_sidecar_path():
    """Get the path for the metadata sidecar file based on current cart."""
    from builder import get_state
    state = get_state()
    cart_path = state.get("cart_path")
    if cart_path:
        base = os.path.splitext(cart_path)[0]
        # Handle .cart.npz double extension
        if base.endswith(".cart"):
            base = base[:-5]
        return base + ".meta.json"
    return os.path.join(str(BUILD_DIR), "_workspace_meta.json")


def _save_metadata_sidecar():
    """Save all file metadata to a sidecar JSON."""
    meta = {}
    for fid, info in files_db.items():
        if info.get("owner") or info.get("description") or info.get("tags"):
            meta[info["name"]] = {
                "owner": info.get("owner", ""),
                "description": info.get("description", ""),
                "tags": info.get("tags", []),
            }
    if meta:
        path = _metadata_sidecar_path()
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(meta, f, indent=2)
        except Exception as e:
            print(f"[Meta] Failed to save sidecar: {e}")


def _load_metadata_sidecar(cart_path: str) -> dict:
    """Load metadata sidecar for a cart. Returns {filename: {owner, description, tags}}."""
    base = os.path.splitext(cart_path)[0]
    if base.endswith(".cart"):
        base = base[:-5]
    meta_path = base + ".meta.json"
    if os.path.exists(meta_path):
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


@app.route("/ingest", methods=["POST"])
def ingest_file():
    """Add a document by path (from the folder browser)."""
    data = request.json or {}
    file_path = data.get("path", "")
    if not file_path or not os.path.isfile(file_path):
        return jsonify({"error": "File not found"}), 404

    filepath = Path(file_path)
    file_id = uuid.uuid4().hex[:8]
    sections = parse_file(filepath)
    chunks = chunk_texts(sections)
    preview = chunks[0]["text"][:200] if chunks else ""

    info = {
        "id": file_id,
        "name": filepath.name,
        "type": filepath.suffix.lstrip(".").lower(),
        "size": os.path.getsize(file_path),
        "chunks": len(chunks),
        "chars": sum(len(c["text"]) for c in chunks),
        "preview": preview,
        "owner": "",
        "description": "",
        "tags": [],
        "path": str(filepath),
        "parsed_chunks": chunks,
    }
    files_db[file_id] = info
    return jsonify({"file": {k: v for k, v in info.items() if k not in ("path", "parsed_chunks")}})


@app.route("/remove/<file_id>", methods=["POST"])
def remove_file(file_id):
    """Soft-remove a file (tombstone). It stays in files_db but is excluded from builds."""
    if file_id not in files_db:
        return jsonify({"error": "File not found"}), 404
    files_db[file_id]["_removed"] = True
    return jsonify({"ok": True})


@app.route("/restore/<file_id>", methods=["POST"])
def restore_file(file_id):
    """Undo a soft-remove."""
    if file_id not in files_db:
        return jsonify({"error": "File not found"}), 404
    files_db[file_id].pop("_removed", None)
    return jsonify({"ok": True})


@app.route("/replace", methods=["POST"])
def replace_file():
    """Replace an existing file with a new upload."""
    replace_id = request.form.get("replace_id")
    uploaded = request.files.getlist("files[]")
    if not uploaded or not replace_id:
        return jsonify({"error": "Missing file or replace_id"}), 400

    # Remove old file
    old_info = files_db.pop(replace_id, None)
    if old_info and old_info.get("path") and os.path.exists(old_info["path"]):
        try:
            os.remove(old_info["path"])
        except OSError:
            pass

    # Process new file
    f = uploaded[0]
    file_id = uuid.uuid4().hex[:8]
    safe_name = f.filename or "unknown"
    save_path = UPLOAD_DIR / f"{file_id}_{safe_name}"
    f.save(str(save_path))

    sections = parse_file(save_path)
    chunks = chunk_texts(sections)
    preview = chunks[0]["text"][:200] if chunks else ""

    info = {
        "id": file_id,
        "name": safe_name,
        "type": save_path.suffix.lstrip(".").lower(),
        "size": os.path.getsize(save_path),
        "chunks": len(chunks),
        "chars": sum(len(c["text"]) for c in chunks),
        "preview": preview,
        "owner": old_info.get("owner", "") if old_info else "",
        "description": old_info.get("description", "") if old_info else "",
        "tags": old_info.get("tags", []) if old_info else [],
        "path": str(save_path),
        "parsed_chunks": chunks,
    }
    files_db[file_id] = info
    return jsonify({"file": {k: v for k, v in info.items() if k not in ("path", "parsed_chunks")}})


@app.route("/delete/<file_id>", methods=["DELETE"])
def delete_file(file_id):
    if file_id not in files_db:
        return jsonify({"error": "File not found"}), 404
    info = files_db.pop(file_id)
    try:
        os.remove(info["path"])
    except OSError:
        pass
    return jsonify({"ok": True})


def _active_files():
    """Return files that haven't been soft-removed."""
    return {fid: info for fid, info in files_db.items() if not info.get("_removed")}


@app.route("/pattern0", methods=["GET"])
def pattern0():
    active = _active_files()
    all_chunks = []
    for info in active.values():
        all_chunks.extend(info["parsed_chunks"])
    return jsonify({
        "cart_name": request.args.get("name", "hackathon-cart"),
        "file_count": len(active),
        "total_chunks": len(all_chunks),
        "files": [
            {"name": info["name"], "chunks": info["chunks"], "owner": info["owner"]}
            for info in active.values()
        ],
        "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
    })


@app.route("/build", methods=["POST"])
def build():
    data = request.json or {}
    cart_name = data.get("cart_name", "hackathon-cart")
    # Sanitize name for filesystem
    cart_name = "".join(c if c.isalnum() or c in "-_" else "-" for c in cart_name)

    active = _active_files()
    all_chunks = []
    for info in active.values():
        all_chunks.extend(info["parsed_chunks"])

    if not all_chunks:
        return jsonify({"error": "No files uploaded"}), 400

    # Gather per-file metadata to pass to builder
    file_meta = {}
    for info in active.values():
        file_meta[info["name"]] = {
            "owner": info.get("owner", ""),
            "description": info.get("description", ""),
            "tags": info.get("tags", []),
        }

    # Build in the source directory if editing an existing cart, otherwise built_carts/
    from builder import get_state
    state = get_state()
    existing_path = state.get("cart_path")
    if existing_path and os.path.exists(existing_path):
        output_dir = os.path.dirname(existing_path)
    else:
        output_dir = str(BUILD_DIR)

    build_cart_async(all_chunks, cart_name, output_dir, file_metadata=file_meta)
    return jsonify({"status": "building", "cart_name": cart_name, "chunks": len(all_chunks)})


@app.route("/build/status", methods=["GET"])
def build_status():
    return jsonify(get_state())


@app.route("/carts", methods=["GET"])
def list_carts():
    """List carts and subdirectories for a given path (or saved folders root)."""
    browse_path = request.args.get("path", "")
    folders = load_cart_folders()

    if browse_path:
        # Browsing a specific directory
        browse = Path(browse_path)
        if not browse.is_dir():
            return jsonify({"carts": [], "subdirs": [], "docs": [], "folders": folders, "current_path": browse_path})

        # Find .cart.npz files in this directory only (not recursive)
        carts = []
        for f in sorted(browse.glob("*.cart.npz"), key=lambda p: p.stat().st_mtime, reverse=True):
            stat = f.stat()
            size_mb = round(stat.st_size / (1024 * 1024), 2)
            manifest_path = f.with_name(f.stem.replace(".cart", "") + ".cart_manifest.json")
            count = "?"
            if manifest_path.exists():
                try:
                    with open(manifest_path) as mf:
                        count = json.load(mf).get("count", "?")
                except Exception:
                    pass
            carts.append({
                "name": f.stem.replace(".cart", ""),
                "filename": f.name,
                "size_mb": size_mb,
                "passages": count,
                "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(stat.st_mtime)),
                "path": str(f),
            })

        # Find subdirectories
        subdirs = []
        try:
            for entry in sorted(os.scandir(str(browse)), key=lambda e: e.name.lower()):
                if entry.is_dir() and not entry.name.startswith("."):
                    subdirs.append({"name": entry.name, "path": str(Path(entry.path).resolve())})
        except PermissionError:
            pass

        # Find ingestable documents
        DOC_EXTS = {".pdf", ".docx", ".doc", ".xlsx", ".xls", ".md", ".txt", ".rtf"}
        docs = []
        try:
            for entry in sorted(os.scandir(str(browse)), key=lambda e: e.name.lower()):
                if entry.is_file() and os.path.splitext(entry.name)[1].lower() in DOC_EXTS:
                    stat = entry.stat()
                    docs.append({
                        "name": entry.name,
                        "path": str(Path(entry.path).resolve()),
                        "size": stat.st_size,
                        "type": os.path.splitext(entry.name)[1].lstrip(".").lower(),
                    })
        except PermissionError:
            pass

        return jsonify({"carts": carts, "subdirs": subdirs, "docs": docs, "folders": folders, "current_path": str(browse.resolve())})

    else:
        # Default: show carts from all saved folders
        carts = []
        seen = set()
        for folder in folders:
            folder_path = Path(folder)
            if not folder_path.exists():
                continue
            for f in folder_path.glob("*.cart.npz"):
                if str(f) in seen:
                    continue
                seen.add(str(f))
                stat = f.stat()
                size_mb = round(stat.st_size / (1024 * 1024), 2)
                manifest_path = f.with_name(f.stem.replace(".cart", "") + ".cart_manifest.json")
                count = "?"
                if manifest_path.exists():
                    try:
                        with open(manifest_path) as mf:
                            count = json.load(mf).get("count", "?")
                    except Exception:
                        pass
                carts.append({
                    "name": f.stem.replace(".cart", ""),
                    "filename": f.name,
                    "size_mb": size_mb,
                    "passages": count,
                    "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(stat.st_mtime)),
                    "path": str(f),
                    "folder": folder,
                })
        carts.sort(key=lambda c: c["modified"], reverse=True)
        return jsonify({"carts": carts, "subdirs": [], "folders": folders, "current_path": ""})


@app.route("/cart_folders", methods=["GET"])
def get_cart_folders():
    return jsonify({"folders": load_cart_folders()})


@app.route("/cart_folders", methods=["POST"])
def add_cart_folder():
    data = request.json or {}
    folder = data.get("folder", "").strip()
    if not folder:
        return jsonify({"error": "No folder provided"}), 400
    if not Path(folder).is_dir():
        return jsonify({"error": f"Not a valid folder: {folder}"}), 400
    folders = load_cart_folders()
    if folder not in folders:
        folders.append(folder)
        save_cart_folders(folders)
    return jsonify({"folders": folders})


@app.route("/browse", methods=["GET"])
def browse_folders():
    """List subdirectories of a given path for the folder browser."""
    path = request.args.get("path", "")
    if not path:
        # Return drive roots on Windows, / on Unix
        import platform
        if platform.system() == "Windows":
            import string
            drives = []
            for letter in string.ascii_uppercase:
                drive = f"{letter}:\\"
                if os.path.exists(drive):
                    drives.append(drive)
            return jsonify({"path": "", "dirs": drives, "is_root": True})
        else:
            path = "/"

    path = os.path.abspath(path)
    if not os.path.isdir(path):
        return jsonify({"error": "Not a directory"}), 400

    dirs = []
    try:
        for entry in sorted(os.scandir(path), key=lambda e: e.name.lower()):
            if entry.is_dir() and not entry.name.startswith("."):
                dirs.append(entry.name)
    except PermissionError:
        pass

    parent = os.path.dirname(path) if path != os.path.dirname(path) else None
    return jsonify({"path": path, "dirs": dirs, "parent": parent, "is_root": False})


@app.route("/cart_folders", methods=["DELETE"])
def remove_cart_folder():
    data = request.json or {}
    folder = data.get("folder", "").strip()
    folders = load_cart_folders()
    if folder in folders:
        folders.remove(folder)
        save_cart_folders(folders)
    return jsonify({"folders": folders})


@app.route("/search", methods=["POST"])
def search():
    data = request.json
    query = data.get("query", "")
    top_k = data.get("top_k", 5)
    state = get_state()
    cart_path = state.get("cart_path")
    if not cart_path:
        # Check if we have a loaded cart path even if build status isn't "done"
        return jsonify({"error": "No cart loaded. Open an existing cart or build a new one first."}), 400
    try:
        results = search_cart(cart_path, query, top_k)
        return jsonify({"results": results})
    except Exception as e:
        return jsonify({"error": f"Search failed: {str(e)}"}), 500


@app.route("/load_cart", methods=["POST"])
def load_cart():
    """Open an existing cart: load its passages into the workspace.

    For large carts (>100 sources), only return summary info — don't create
    individual file cards. The cart is still searchable.
    """
    data = request.json or {}
    cart_path = data.get("cart_path", "")
    if not cart_path or not os.path.exists(cart_path):
        return jsonify({"error": "Cart not found"}), 404

    import numpy as np
    try:
        cart_data = np.load(cart_path, allow_pickle=True)
    except Exception:
        import pickle
        with open(cart_path, "rb") as f:
            pkl = pickle.load(f)
        # Normalize pkl format
        class FakeNpz:
            def __getitem__(self, key):
                if key == "passages":
                    return np.array(pkl.get("passages", pkl.get("texts", [])), dtype=object)
                if key == "embeddings":
                    return pkl.get("embeddings", np.array([]))
                return pkl.get(key, np.array([]))
        cart_data = FakeNpz()

    passages = list(cart_data["passages"])
    total_passages = len(passages)

    MAX_FILE_CARDS = 100  # Don't create cards beyond this

    # Group passages by source file
    source_groups: dict[str, list[dict]] = {}
    for i, passage in enumerate(passages):
        text = str(passage)
        first_line = text.split("\n")[0] if "\n" in text else ""
        body = "\n".join(text.split("\n")[1:]) if "\n" in text else text
        source = first_line.split(" (part ")[0].strip() if " (part " in first_line else first_line.strip()
        if not source:
            source = f"passage_{i}"
        source_groups.setdefault(source, []).append({
            "text": body,
            "page": None,
            "source": source,
            "cart_index": i,
        })

    # Load saved metadata sidecar if it exists
    saved_meta = _load_metadata_sidecar(cart_path)

    # Clear current workspace
    files_db.clear()
    cart_files = []
    truncated = len(source_groups) > MAX_FILE_CARDS

    for idx, (source, chunks) in enumerate(source_groups.items()):
        if idx >= MAX_FILE_CARDS:
            break
        file_id = uuid.uuid4().hex[:8]
        preview = chunks[0]["text"][:200] if chunks else ""
        ext = os.path.splitext(source)[1].lstrip(".").lower() if "." in source else "txt"
        # Restore saved metadata if available
        file_meta = saved_meta.get(source, {})
        info = {
            "id": file_id,
            "name": source,
            "type": ext,
            "size": sum(len(c["text"]) for c in chunks),
            "chunks": len(chunks),
            "chars": sum(len(c["text"]) for c in chunks),
            "preview": preview,
            "owner": file_meta.get("owner", ""),
            "description": file_meta.get("description", ""),
            "tags": file_meta.get("tags", []),
            "path": "",
            "parsed_chunks": chunks,
            "from_cart": True,
        }
        files_db[file_id] = info
        cart_files.append({k: v for k, v in info.items() if k not in ("path", "parsed_chunks", "from_cart")})

    # Derive cart name from filename
    cart_name = os.path.basename(cart_path).replace(".cart.npz", "").replace(".npz", "").replace(".pkl", "")

    # Update build state so search knows about this cart
    from builder import build_state, _lock
    with _lock:
        build_state["status"] = "done"
        build_state["cart_path"] = cart_path
        build_state["progress"] = 1.0

    return jsonify({
        "ok": True,
        "cart_path": cart_path,
        "cart_name": cart_name,
        "files": cart_files,
        "total_passages": total_passages,
        "total_sources": len(source_groups),
        "truncated": truncated,
        "showing": min(len(source_groups), MAX_FILE_CARDS),
    })


@app.route("/deploy", methods=["POST"])
def deploy():
    data = request.json or {}
    target = data.get("target", "137.184.227.79:8040")
    state = get_state()
    cart_path = state.get("cart_path")
    if not cart_path or state["status"] != "done":
        return jsonify({"error": "No cart built yet"}), 400

    # Upload cart to droplet writable endpoint
    try:
        url = f"http://{target}/api/upload_cartridge"
        with open(cart_path, "rb") as f:
            resp = requests.post(
                url,
                files={"cartridge": (os.path.basename(cart_path), f)},
                headers={"Authorization": "Bearer YOUR_MEMBOT_WRITE_KEY"},
                timeout=60,
            )
        if resp.ok:
            return jsonify({"deployed": True, "cart_name": os.path.basename(cart_path), "response": resp.json()})
        else:
            return jsonify({"deployed": False, "error": f"Server returned {resp.status_code}: {resp.text}"}), 502
    except Exception as e:
        return jsonify({"deployed": False, "error": str(e)}), 502


@app.route("/clear_workspace", methods=["POST"])
def clear_workspace():
    """Clear all workspace state — files, build state, metadata."""
    files_db.clear()
    from builder import build_state, _lock
    with _lock:
        build_state["status"] = "idle"
        build_state["cart_path"] = None
        build_state["progress"] = 0.0
        build_state["chunks_done"] = 0
        build_state["chunks_total"] = 0
    return jsonify({"ok": True})


@app.route("/has_changes", methods=["GET"])
def has_changes():
    """Check if there are unsaved changes (files added/removed since last build)."""
    active = _active_files()
    state = get_state()
    has_files = len(active) > 0
    has_built = state.get("status") == "done" and state.get("cart_path")
    return jsonify({
        "has_files": has_files,
        "has_built": bool(has_built),
        "file_count": len(active),
        "message": "Changes won't be saved until you click Build/Update Cart." if has_files else "",
    })


if __name__ == "__main__":
    print("Cart Builder GUI — http://localhost:5000")
    # IMPORTANT: use_reloader=False — the reloader detects torch/cuda file changes
    # during model loading and kills the build thread mid-build.
    # For development, restart manually. In production, use gunicorn.
    app.run(host="0.0.0.0", port=5000, debug=True, use_reloader=False)
