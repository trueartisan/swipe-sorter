import argparse
import hashlib
import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from flask import Flask, jsonify, request, send_file, abort, render_template

try:
    from PIL import Image, ExifTags, ImageOps
    PIL_OK = True
except ImportError:
    PIL_OK = False

try:
    try:
        import pi_heif as pillow_heif  # decoder-only, LGPL wheel (used for releases)
    except ImportError:
        import pillow_heif
    pillow_heif.register_heif_opener()
    HEIF_OK = True
except ImportError:
    HEIF_OK = False

try:
    import numpy as np
    import onnxruntime as ort
    EMBED_LIBS_OK = True
except Exception:
    EMBED_LIBS_OK = False

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif", ".bmp", ".tiff"}
VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".3gp", ".webm", ".m4v"}
TRASH_DIRNAME = "_SwipeSort_Trash"
APP_VERSION = "1.0.1"

# Files already named IMG_/VID_YYYYMMDD_GGGG_HHMMSS(_NNN).ext carry their sort
# position (date, duplicate-group number, time) right in the filename, so
# they can be ordered without recomputing anything. GGGG groups images that
# were found to resemble each other (same photo, different quality/size) so
# they land next to each other within that day instead of being scattered.
RENAMED_RE = re.compile(r'^(?:IMG|VID)_(\d{8})_(\d{4})_(\d{2})(\d{2})(\d{2})(?:_\d+)?\.[A-Za-z0-9]+$', re.IGNORECASE)

# Thresholds for the live (non-cached) resemblance grouping below, chosen to
# match the one-time batch rename: tight enough that unrelated photos don't
# chain together into one giant false group, loose enough to still catch
# real same-photo-different-quality duplicates.
GROUP_HAMMING_THRESHOLD = 2
GROUP_AR_TOLERANCE = 0.08

APP_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent

RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR))

if getattr(sys, "frozen", False):
    DATA_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "SwipeSorter"
else:
    DATA_DIR = APP_DIR
DATA_DIR.mkdir(parents=True, exist_ok=True)

STATE_PATH = DATA_DIR / ".swipesort_state.json"
CONFIG_PATH = DATA_DIR / "config.json"
THUMB_CACHE_DIR = DATA_DIR / ".swipesort_thumbs"
THUMB_CACHE_DIR.mkdir(exist_ok=True)
HISTORY_PATH = DATA_DIR / ".swipesort_history.json"

IDLE_SHUTDOWN_SECONDS = 180

# Max thumbnails per side strip ("Just sorted" / "Next"). The strips scroll,
# so this is how far back/ahead you can scroll, not how many fit on screen.
RAIL_MAX = 120

app = Flask(__name__, template_folder=str(RESOURCE_DIR / "templates"), static_folder=str(RESOURCE_DIR / "static"))
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0


def manifest_path_for(roots) -> Path:
    key = hashlib.sha1("|".join(sorted(roots)).encode("utf-8", "surrogateescape")).hexdigest()[:12]
    return DATA_DIR / f".swipesort_manifest_{key}.json"

ALLOWED_HOSTS = {"127.0.0.1", "localhost"}


def _hostname(hostport: str) -> str:
    hostport = (hostport or "").strip().lower()
    if hostport.startswith("["):
        return hostport[1:hostport.find("]")]
    return hostport.rsplit(":", 1)[0]


@app.before_request
def _security_checks():
    if _hostname(request.host) not in ALLOWED_HOSTS:
        abort(403)
    if request.method != "GET":
        origin = request.headers.get("Origin")
        if origin != f"{request.scheme}://{request.host}":
            abort(403)
    if request.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
        abort(403)


@app.after_request
def _security_headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


LOCK = threading.Lock()
STATE = {
    "ready": False,
    "building": False,
    "enriching": False,
    "error": None,
    "last_ping": time.time(),
    "progress": {"scanned": 0, "total": 0},
    "items": [],
    "by_id": {},
    "decisions": {},
    "history": [],
    "roots": [],
    "look": {"state": "off", "done": 0, "total": 0, "restart": False},
}


def file_id(path: str) -> str:
    return hashlib.sha1(path.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def partial_hash(path: Path, size: int) -> str:
    h = hashlib.md5()
    h.update(str(size).encode())
    try:
        with open(path, "rb") as f:
            h.update(f.read(1024 * 256))
            if size > 1024 * 256:
                f.seek(max(0, size - 1024 * 256))
                h.update(f.read(1024 * 256))
    except OSError:
        pass
    return h.hexdigest()


def average_hash(path: Path):
    if not PIL_OK:
        return None
    try:
        with Image.open(path) as im:
            im = im.convert("L").resize((8, 8), Image.LANCZOS)
            pixels = list(im.getdata())
        avg = sum(pixels) / len(pixels)
        bits = "".join("1" if p > avg else "0" for p in pixels)
        return int(bits, 2)
    except Exception:
        return None


def diff_hash_and_size(path: Path):
    """64-bit difference-hash plus (width, height) after EXIF orientation,
    used only for the live resemblance grouping of files that don't already
    carry a baked-in group number in their filename. Distinct from
    average_hash() above, which the EXACT DUP / SIMILAR badges still use."""
    if not PIL_OK:
        return None, None, None
    try:
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im)
            w, h = im.size
            small = im.convert("L").resize((9, 8), Image.LANCZOS)
            pixels = list(small.getdata())
        bits = 0
        for row in range(8):
            base = row * 9
            for col in range(8):
                bits = (bits << 1) | (1 if pixels[base + col] > pixels[base + col + 1] else 0)
        return bits, w, h
    except Exception:
        return None, None, None


def _hamming(a, b):
    return bin(a ^ b).count("1")


def _cluster_group_numbers(day_items):
    """day_items: list of dicts with 'path', 'hhmmss', 'is_image'. Returns a
    list of group numbers (1-based, parallel to day_items) such that images
    that resemble each other share a number, ordered by each group's
    earliest time within the day. Items that can't be hashed (videos, unreadable
    files) each get their own singleton group."""
    n = len(day_items)
    hashes = [None] * n
    ars = [None] * n
    for i, it in enumerate(day_items):
        if it.get("is_image"):
            h, w, ht = diff_hash_and_size(Path(it["path"]))
            hashes[i] = h
            if w and ht:
                ars[i] = max(w, ht) / max(1, min(w, ht))

    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    for i in range(n):
        if hashes[i] is None or ars[i] is None:
            continue
        for j in range(i + 1, n):
            if hashes[j] is None or ars[j] is None:
                continue
            ar_diff = abs(ars[i] - ars[j]) / max(ars[i], ars[j])
            if ar_diff > GROUP_AR_TOLERANCE:
                continue
            if _hamming(hashes[i], hashes[j]) <= GROUP_HAMMING_THRESHOLD:
                union(i, j)

    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    group_min_time = {r: min(day_items[i]["hhmmss"] for i in idxs) for r, idxs in groups.items()}
    ordered = sorted(groups.keys(), key=lambda r: group_min_time[r])
    group_num = [0] * n
    for gi, r in enumerate(ordered, start=1):
        for i in groups[r]:
            group_num[i] = gi
    return group_num


# ---------------------------------------------------------------------------
# Look-alike finder. An offline image model (DINOv2-small, ONNX) turns each
# photo into a 384-number fingerprint, cached next to the other app data.
# Photos whose fingerprints are very close (same scene, any date, crop or
# compression) are pulled next to each other in the queue, and the sharpest,
# largest copy of each group is marked BEST. Nothing is renamed or uploaded.
# If onnxruntime, numpy or the model file is missing, the feature stays off
# and the app behaves exactly as before.
# ---------------------------------------------------------------------------
EMBED_MODEL_PATHS = [APP_DIR / "models" / "model.onnx", RESOURCE_DIR / "models" / "model.onnx"]
EMBED_CACHE_PATH = DATA_DIR / ".swipesort_embeds.npz"
EMBED_TAG = "dinov2-small-fp32-224-v1"
EMBED_DIM = 384
LOOK_SIM_THRESHOLD = 0.93
LOOK_MAX_GROUP = 60
EMBED_MAX_BYTES = 60 * 1024 * 1024

_LOOK = {"lock": threading.Lock(), "run": threading.Lock(), "gen": 0,
         "recs": [], "vecs": None, "sess": None, "tried": False}

if EMBED_LIBS_OK:
    _EMB_MEAN = np.array([0.485, 0.456, 0.406], np.float32)
    _EMB_STD = np.array([0.229, 0.224, 0.225], np.float32)


def _embed_model_file():
    for p in EMBED_MODEL_PATHS:
        if p.exists():
            return p
    return None


def _embed_session():
    if _LOOK["tried"]:
        return _LOOK["sess"]
    _LOOK["tried"] = True
    p = _embed_model_file()
    if not (EMBED_LIBS_OK and PIL_OK and p):
        return None
    try:
        so = ort.SessionOptions()
        so.intra_op_num_threads = max(1, (os.cpu_count() or 2) // 2)
        _LOOK["sess"] = ort.InferenceSession(str(p), so, providers=["CPUExecutionProvider"])
    except Exception as e:
        print("[lookalike] model could not be loaded:", e)
    return _LOOK["sess"]


def _embed_prep(path):
    """Model input (3x224x224, float32) plus (width, height, sharpness)."""
    with Image.open(path) as im:
        w0, h0 = im.size
        try:
            im.draft("RGB", (448, 448))
        except Exception:
            pass
        im = ImageOps.exif_transpose(im).convert("RGB")
    small = im.resize((224, 224), Image.BICUBIC)
    g = im.convert("L")
    scale = 256.0 / max(g.size)
    g = g.resize((max(8, round(g.width * scale)), max(8, round(g.height * scale))), Image.BILINEAR)
    arr = (np.asarray(small, np.float32) / 255.0 - _EMB_MEAN) / _EMB_STD
    ga = np.asarray(g, np.float32)
    lap = ga[1:-1, 1:-1] * 4 - ga[:-2, 1:-1] - ga[2:, 1:-1] - ga[1:-1, :-2] - ga[1:-1, 2:]
    return arr.transpose(2, 0, 1), (int(w0), int(h0), float(lap.var()))


def _embed_key(path, size):
    """Content key (size + first/last 64 KB) so renamed files keep their fingerprint."""
    try:
        h = hashlib.md5()
        h.update(str(size).encode())
        with open(path, "rb") as f:
            h.update(f.read(65536))
            if size > 131072:
                f.seek(size - 65536)
                h.update(f.read(65536))
        return h.hexdigest()
    except OSError:
        return None


def _load_embed_cache():
    try:
        with np.load(EMBED_CACHE_PATH, allow_pickle=False) as z:
            meta = json.loads(z["meta"].tobytes().decode("utf-8"))
            vecs = np.array(z["vecs"])
        recs = meta["recs"]
        if meta.get("tag") != EMBED_TAG or len(recs) != len(vecs) or vecs.shape[1:] != (EMBED_DIM,):
            raise ValueError("cache does not match this model")
        return recs, vecs
    except Exception:
        return [], np.zeros((0, EMBED_DIM), np.float16)


def _save_embed_cache(recs, vecs):
    tmp = EMBED_CACHE_PATH.with_name(EMBED_CACHE_PATH.name + ".tmp")
    meta = json.dumps({"tag": EMBED_TAG, "recs": recs}).encode("utf-8")
    with open(tmp, "wb") as f:
        np.savez(f, meta=np.frombuffer(meta, np.uint8), vecs=vecs)
    os.replace(tmp, EMBED_CACHE_PATH)


def _lookalike_apply(items):
    """Pull look-alikes next to each other using cached fingerprints and mark
    the best of each group. Returns the (re)ordered list; on any problem it
    returns the list unchanged."""
    STATE["look"] = {"state": "off", "done": 0, "total": 0, "restart": False}
    if not (EMBED_LIBS_OK and PIL_OK):
        STATE["look"]["reason"] = "onnxruntime/numpy not installed"
        return items
    try:
        return _lookalike_apply_inner(items)
    except Exception as e:
        print("[lookalike] skipped:", e)
        return items


def _lookalike_apply_inner(items):
    with _LOOK["lock"]:
        if _LOOK["vecs"] is None:
            _LOOK["recs"], _LOOK["vecs"] = _load_embed_cache()
        recs, vecs = list(_LOOK["recs"]), _LOOK["vecs"]
    by_path = {r["p"]: i for i, r in enumerate(recs)}
    by_key = {r["k"]: i for i, r in enumerate(recs) if r.get("k")}
    for it in items:
        for f in ("_vi", "_comp", "look_n", "look_best"):
            it.pop(f, None)
        if it["kind"] != "image" or not recs:
            continue
        i = by_path.get(it["path"])
        if i is None or recs[i]["s"] != it["size"]:
            i = None
            k = _embed_key(it["path"], it["size"])
            j = by_key.get(k) if k else None
            if j is not None and recs[j]["s"] == it["size"]:
                i = j
        if i is not None:
            it["_vi"] = i

    n_items = len(items)
    parent = list(range(n_items))
    size = [1] * n_items

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra
            size[ra] += size[rb]

    # 1) photos the day-by-day hash check already put together stay together
    first = {}
    for p, it in enumerate(items):
        key = (it["_yyyymmdd"], it["kind"], it.get("_group"))
        if key in first:
            union(first[key], p)
        else:
            first[key] = p

    # 2) fingerprint clusters: each photo joins the earliest photo (the
    # cluster's leader) it is close enough to, so clusters can't chain.
    pos_list = [p for p, it in enumerate(items) if "_vi" in it]
    emb_linked = set()
    if pos_list:
        V = np.asarray(vecs[[items[p]["_vi"] for p in pos_list]], dtype=np.float32)
        V /= np.maximum(np.linalg.norm(V, axis=1, keepdims=True), 1e-6)
        leaders = np.empty_like(V)
        n_lead = 0
        members = []
        for k in range(len(pos_list)):
            if n_lead:
                s = leaders[:n_lead] @ V[k]
                j = int(s.argmax())
                if s[j] >= LOOK_SIM_THRESHOLD:
                    members[j].append(pos_list[k])
                    continue
            leaders[n_lead] = V[k]
            members.append([pos_list[k]])
            n_lead += 1
        for mem in members:
            if len(mem) < 2:
                continue
            roots = {find(p) for p in mem}
            if sum(size[r] for r in roots) > LOOK_MAX_GROUP:
                continue
            for p in mem[1:]:
                union(mem[0], p)
            for p in mem:
                items[p]["look_n"] = len(mem) - 1
            emb_linked.update(mem)

    comps = {}
    for p in range(n_items):
        comps.setdefault(find(p), []).append(p)

    # 3) best photo of each fingerprint-linked group: among the copies with
    # (nearly) the highest resolution, the biggest file (re-saves and blurry
    # shots shrink; sharpness alone is fooled by compression noise, so it only
    # breaks ties), then the earliest in the queue.
    for r, mem in comps.items():
        if len(mem) < 2 or not any(q in emb_linked for q in mem):
            continue
        for q in mem:
            items[q]["_comp"] = r
        cand = [q for q in mem if "_vi" in items[q]]
        if len(cand) < 2:
            continue
        area = {q: recs[items[q]["_vi"]].get("w", 0) * recs[items[q]["_vi"]].get("h", 0) for q in cand}
        amax = max(area.values())
        pool = [q for q in cand if area[q] >= 0.9 * amax] or cand
        best = max(pool, key=lambda q: (items[q]["size"], recs[items[q]["_vi"]].get("q", 0.0), -q))
        items[best]["look_best"] = True

    # 4) each group sits where its earliest member was
    out, emitted = [], set()
    for p in range(n_items):
        r = find(p)
        if r in emitted:
            continue
        emitted.add(r)
        out.extend(items[q] for q in comps[r])

    groups = sum(1 for r, mem in comps.items() if len(mem) > 1 and any(q in emb_linked for q in mem))
    print(f"[lookalike] {len(pos_list)} fingerprints used, {groups} look-alike groups linked")
    STATE["look"]["groups"] = groups
    return out


def _lookalike_start(items):
    """Fingerprint photos that aren't cached yet, in the background. Their
    links take effect the next time the app starts."""
    if not (EMBED_LIBS_OK and PIL_OK):
        return
    todo = [(it["path"], it["size"]) for it in items
            if it["kind"] == "image" and "_vi" not in it and it["size"] <= EMBED_MAX_BYTES]
    look = STATE["look"]
    look.update({"state": "idle", "done": 0, "total": len(todo), "added": 0, "restart": False})
    if not todo:
        return
    if _embed_model_file() is None:
        look["state"] = "off"
        look["reason"] = "model file not found"
        return
    _LOOK["gen"] += 1
    threading.Thread(target=_lookalike_job, args=(_LOOK["gen"], todo, look), daemon=True).start()


def _lookalike_job(gen, todo, look):
    with _LOOK["run"]:
        if gen != _LOOK["gen"]:
            return
        sess = _embed_session()
        if sess is None:
            look["state"] = "off"
            look["reason"] = "model could not be loaded"
            return
        look["state"] = "running"
        new_recs, new_vecs = [], []

        def flush():
            nonlocal new_recs, new_vecs
            if not new_recs:
                return
            with _LOOK["lock"]:
                old = _LOOK["vecs"]
                add = np.asarray(new_vecs, np.float16)
                vecs = np.concatenate([old, add]) if old is not None and len(old) else add
                recs = _LOOK["recs"] + new_recs
                _LOOK["recs"], _LOOK["vecs"] = recs, vecs
            _save_embed_cache(recs, vecs)
            look["added"] += len(new_recs)
            new_recs, new_vecs = [], []

        try:
            for i in range(0, len(todo), 8):
                if gen != _LOOK["gen"]:
                    break
                batch, metas = [], []
                for path, size in todo[i:i + 8]:
                    try:
                        arr, q = _embed_prep(path)
                        batch.append(arr)
                        metas.append((path, size, q))
                    except Exception:
                        pass
                    look["done"] += 1
                if batch:
                    out = sess.run(None, {"pixel_values": np.stack(batch)})[0][:, 0, :]
                    out = out / np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-6)
                    for (path, size, q), v in zip(metas, out):
                        new_recs.append({"p": path, "s": size, "k": _embed_key(path, size),
                                         "w": q[0], "h": q[1], "q": round(q[2], 2)})
                        new_vecs.append(v.astype(np.float16))
                    if len(new_recs) >= 100:
                        flush()
                time.sleep(0.02)
            flush()
            look["state"] = "done"
            look["restart"] = look.get("added", 0) > 0
        except Exception as e:
            print("[lookalike] stopped:", e)
            try:
                flush()
            except Exception:
                pass
            look["state"] = "error"


def exif_datetime(path: Path):
    if not PIL_OK:
        return None
    try:
        with Image.open(path) as im:
            exif = im.getexif()
            if not exif:
                return None
            for tag_id, value in exif.items():
                tag = ExifTags.TAGS.get(tag_id, tag_id)
                if tag in ("DateTimeOriginal", "DateTime"):
                    return value
    except Exception:
        return None
    return None


def scan_files_fast(roots):
    all_files = []
    for root in roots:
        root_path = Path(root).expanduser().resolve()
        label = root_path.name or str(root_path)
        top_slot_dirs = _slot_dir_set()
        for dirpath, dirnames, filenames in os.walk(root_path):
            skip = top_slot_dirs if Path(dirpath) == root_path else set()
            dirnames[:] = [d for d in dirnames
                           if d != TRASH_DIRNAME and not d.startswith(".") and d.lower() not in skip]
            for fn in filenames:
                ext = Path(fn).suffix.lower()
                if ext in IMAGE_EXTS or ext in VIDEO_EXTS:
                    all_files.append((root_path, label, Path(dirpath) / fn, ext))

    STATE["progress"]["total"] = len(all_files)
    STATE["progress"]["scanned"] = 0

    items = []
    for root_path, label, full_path, ext in all_files:
        try:
            stat = full_path.stat()
        except OSError:
            continue
        is_video = ext in VIDEO_EXTS
        kind = "video" if is_video else "image"

        date = None
        if not is_video:
            date = exif_datetime(full_path)
        if not date:
            date = time.strftime("%Y:%m:%d %H:%M:%S", time.localtime(stat.st_mtime))

        iid = file_id(str(full_path))
        items.append({
            "id": iid,
            "path": str(full_path),
            "root": str(root_path),
            "source": label,
            "kind": kind,
            "ext": ext,
            "size": stat.st_size,
            "date": date,
        })
        STATE["progress"]["scanned"] += 1

    # --- Sort order: date, then duplicate/resemblance group, then time ---
    # A file already named IMG_/VID_YYYYMMDD_GGGG_HHMMSS(.ext) carries its own
    # position; anything else (new files, a different naming scheme)
    # falls back to EXIF/mtime date and gets grouped live, per-day, by a
    # difference-hash + aspect-ratio check so look-alikes still land together.
    for it in items:
        m = RENAMED_RE.match(Path(it["path"]).name)
        if m:
            it["_yyyymmdd"] = m.group(1)
            it["_static_group"] = int(m.group(2))
            it["_hhmmss"] = m.group(3) + m.group(4) + m.group(5)
        else:
            it["_static_group"] = None
            try:
                t = time.strptime(it["date"], "%Y:%m:%d %H:%M:%S")
                it["_yyyymmdd"] = time.strftime("%Y%m%d", t)
                it["_hhmmss"] = time.strftime("%H%M%S", t)
            except Exception:
                it["_yyyymmdd"] = "00000000"
                it["_hhmmss"] = "000000"

    by_day = {}
    for it in items:
        by_day.setdefault(it["_yyyymmdd"], []).append(it)

    for day_items in by_day.values():
        if all(it["_static_group"] is not None for it in day_items):
            for it in day_items:
                it["_group"] = it["_static_group"]
        else:
            cluster_input = [{"path": it["path"], "hhmmss": it["_hhmmss"], "is_image": it["kind"] == "image"}
                              for it in day_items]
            group_nums = _cluster_group_numbers(cluster_input)
            for it, g in zip(day_items, group_nums):
                it["_group"] = g

    # IMG_ and VID_ files are numbered separately, so on a day that has both,
    # raw group numbers would interleave unrelated photos and videos. Such
    # days are ordered by each group's earliest time instead. Days with only
    # one kind keep the plain group-number order they always had.
    for day_items in by_day.values():
        if len({it["kind"] for it in day_items}) > 1:
            gmin = {}
            for it in day_items:
                k = (it["kind"], it["_group"])
                if k not in gmin or it["_hhmmss"] < gmin[k]:
                    gmin[k] = it["_hhmmss"]
            for it in day_items:
                it["_gtime"] = gmin[(it["kind"], it["_group"])]
        else:
            for it in day_items:
                it["_gtime"] = ""

    def sort_key(it):
        return (it["_yyyymmdd"], it["_gtime"], it.get("_group", 0), it["kind"], it["_hhmmss"], it["path"])

    items.sort(key=sort_key)
    return items


def enrich_items(roots, items, hash_only=None):
    to_hash = items if hash_only is None else hash_only

    for it in to_hash:
        full_path = Path(it["path"])
        try:
            ph = partial_hash(full_path, it["size"])
        except Exception:
            ph = None

        ah = None
        if it["kind"] == "image" and it["size"] < 40 * 1024 * 1024:
            ah = average_hash(full_path)

        with LOCK:
            it["phash"] = ph
            it["ahash"] = ah

    with LOCK:
        md5_groups = {}
        ahash_groups = {}
        for it in items:
            if it.get("phash"):
                md5_groups.setdefault(it["phash"], []).append(it)
            if it.get("ahash") is not None:
                ahash_groups.setdefault(it["ahash"], []).append(it)
        for its in md5_groups.values():
            n = len(its) - 1
            for it in its:
                if n > 0:
                    it["exact_dup_count"] = n
                else:
                    it.pop("exact_dup_count", None)
        for its in ahash_groups.values():
            n = len(its) - 1
            for it in its:
                if n > 0:
                    it["similar_count"] = n
                else:
                    it.pop("similar_count", None)

    manifest_path = manifest_path_for([str(Path(r).resolve()) for r in roots])
    manifest_path.write_text(json.dumps({
        "roots": [str(Path(r).resolve()) for r in roots],
        "items": items,
    }))


def _load_cached_manifest(roots):
    manifest_path = manifest_path_for([str(Path(r).resolve()) for r in roots])
    if not manifest_path.exists():
        return None
    try:
        cached = json.loads(manifest_path.read_text())
        if cached.get("roots") == [str(Path(r).resolve()) for r in roots]:
            return cached["items"]
    except Exception:
        pass
    return None


def _load_json(path, default):
    if path.exists():
        try:
            return json.loads(path.read_text())
        except Exception:
            return default
    return default


def load_decisions():
    return _load_json(STATE_PATH, {})


def save_decisions():
    STATE_PATH.write_text(json.dumps(STATE["decisions"]))
    HISTORY_PATH.write_text(json.dumps(STATE["history"][-2000:]))


def load_config():
    return _load_json(CONFIG_PATH, {})


def save_recent(folders):
    cfg = load_config()
    cfg["folders"] = folders
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2))


SLOT_COUNT = 3
_BAD_NAME_CHARS = set('<>:"/\\|?*')
_RESERVED_NAMES = {"con", "prn", "aux", "nul"} | {f"com{i}" for i in range(1, 10)} | {f"lpt{i}" for i in range(1, 10)}


def is_decided(v):
    return v in ("keep", "delete") or (isinstance(v, str) and v.startswith("move:"))


def is_gone_from_place(v):
    return v == "delete" or (isinstance(v, str) and v.startswith("move:"))


def valid_action(a):
    return a in ("keep", "delete") or (isinstance(a, str) and a in {f"move:{k}" for k in range(1, SLOT_COUNT + 1)})


def custom_slot_names():
    raw = load_config().get("slots") or []
    out = []
    for i in range(SLOT_COUNT):
        n = raw[i] if i < len(raw) and isinstance(raw[i], str) else ""
        out.append(n.strip())
    return out


def slot_name(k):
    return custom_slot_names()[k - 1] or f"Folder{k}"


def _slot_dir_set():
    return {slot_name(k).lower() for k in range(1, SLOT_COUNT + 1)}


def _validate_slot_name(name, k):
    if len(name) > 40:
        return "That name is too long (40 characters max)."
    if any(c in _BAD_NAME_CHARS for c in name) or any(ord(c) < 32 for c in name):
        return 'A folder name can\'t contain any of these: < > : " / \\ | ? *'
    if name.startswith(".") or name.endswith((".", " ")):
        return "A folder name can't start with a dot or end with a dot or space."
    if name.lower() in _RESERVED_NAMES:
        return "Windows doesn't allow that name for a folder."
    if name.lower() == TRASH_DIRNAME.lower():
        return "That name is used by the trash folder."
    for other in range(1, SLOT_COUNT + 1):
        if other != k and slot_name(other).lower() == name.lower():
            return "Another slot already uses that name."
    return None


def _slot_dest(it, k):
    return Path(it["root"]) / slot_name(k) / Path(it["path"]).name


def _live_disk_counts(roots):
    in_folder = 0
    in_trash = 0
    slot_counts = {k: 0 for k in range(1, SLOT_COUNT + 1)}
    name_to_k = {slot_name(k).lower(): k for k in range(1, SLOT_COUNT + 1)}
    for root in roots:
        root_path = Path(root).expanduser().resolve()
        trash_path = root_path / TRASH_DIRNAME
        for dirpath, dirnames, filenames in os.walk(root_path):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            dp = Path(dirpath)
            inside_trash = dp == trash_path or trash_path in dp.parents
            slot_k = None
            if not inside_trash and dp != root_path:
                try:
                    slot_k = name_to_k.get(dp.relative_to(root_path).parts[0].lower())
                except ValueError:
                    slot_k = None
            for fn in filenames:
                ext = Path(fn).suffix.lower()
                if ext in IMAGE_EXTS or ext in VIDEO_EXTS:
                    if inside_trash:
                        in_trash += 1
                    elif slot_k:
                        slot_counts[slot_k] += 1
                    else:
                        in_folder += 1
    return {"in_folder": in_folder, "in_trash": in_trash, "slot_counts": slot_counts}


def _reconcile_decisions(items):
    changed = False
    for it in items:
        if is_gone_from_place(STATE["decisions"].get(it["id"])) and os.path.exists(it["path"]):
            STATE["decisions"].pop(it["id"], None)
            changed = True
    if changed:
        save_decisions()


def _merge_cached_hashes(fresh_items, cached_items):
    cached_by_path = {it["path"]: it for it in cached_items}
    new_items = []
    for it in fresh_items:
        old = cached_by_path.get(it["path"])
        if old and old.get("size") == it.get("size"):
            it["phash"] = old.get("phash")
            it["ahash"] = old.get("ahash")
            if "exact_dup_count" in old:
                it["exact_dup_count"] = old["exact_dup_count"]
            if "similar_count" in old:
                it["similar_count"] = old["similar_count"]
        else:
            new_items.append(it)
    return new_items


def init(roots, rescan):
    STATE["building"] = True
    STATE["ready"] = False
    STATE["error"] = None
    STATE["enriching"] = False
    try:
        items = scan_files_fast(roots)
        items = _lookalike_apply(items)
        cached_items = None if rescan else _load_cached_manifest(roots)
        new_items = _merge_cached_hashes(items, cached_items) if cached_items is not None else items

        with LOCK:
            STATE["items"] = items
            STATE["by_id"] = {it["id"]: it for it in items}
            STATE["decisions"] = load_decisions()
            _reconcile_decisions(items)
            hist = _load_json(HISTORY_PATH, [])
            STATE["history"] = _normalize_history(hist)
            STATE["roots"] = roots
            STATE["ready"] = True
        print(f"[ready] {len(items)} files indexed, {len(new_items)} new. "
              f"{sum(1 for v in STATE['decisions'].values() if v in ('keep','delete'))} already decided.")
        _lookalike_start(items)

        if new_items:
            STATE["enriching"] = True
            try:
                enrich_items(roots, items, hash_only=None if cached_items is None else new_items)
            finally:
                STATE["enriching"] = False
    except Exception as e:
        STATE["error"] = f"Couldn't scan that folder: {e}"
        print("[error]", e)
    finally:
        STATE["building"] = False


def start_scan(roots, rescan=False):
    threading.Thread(target=init, args=(roots, rescan), daemon=True).start()


def run_folder_dialog_subprocess():
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass
        import tkinter as tk
        from tkinter import filedialog
        r = tk.Tk(); r.withdraw(); r.attributes("-topmost", True)
        p = filedialog.askdirectory(title="Choose a folder of photos/videos", mustexist=True)
        print(p or "", end="")
    except Exception:
        pass


def pick_folder_dialog():
    if getattr(sys, "frozen", False):
        cmd = [sys.executable, "--pick-folder-dialog"]
    else:
        code = (
            "import ctypes\n"
            "try:\n    ctypes.windll.shcore.SetProcessDpiAwareness(2)\n"
            "except Exception:\n"
            "    try:\n        ctypes.windll.user32.SetProcessDPIAware()\n"
            "    except Exception:\n        pass\n"
            "import tkinter as tk\n"
            "from tkinter import filedialog\n"
            "r = tk.Tk(); r.withdraw(); r.attributes('-topmost', True)\n"
            "p = filedialog.askdirectory(title='Choose a folder of photos/videos', mustexist=True)\n"
            "print(p or '', end='')\n"
        )
        cmd = [sys.executable, "-c", code]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    out = subprocess.run(cmd, capture_output=True, text=True,
                         timeout=600, creationflags=flags)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip().splitlines()[-1] if out.stderr.strip() else "dialog failed")
    return os.path.normpath(out.stdout) if out.stdout else ""


@app.route("/")
def index():
    asset_ver = str(int(max(
        (RESOURCE_DIR / "static" / "app.js").stat().st_mtime,
        (RESOURCE_DIR / "static" / "style.css").stat().st_mtime,
    )))
    return render_template("index.html", asset_ver=asset_ver, app_version=APP_VERSION)


@app.route("/api/status")
def api_status():
    with LOCK:
        if STATE["ready"]:
            mode = "ready"
        elif STATE["building"]:
            mode = "building"
        else:
            mode = "setup"
        recent = [f for f in load_config().get("folders", []) if os.path.isdir(f)]
        return jsonify({
            "mode": mode,
            "ready": STATE["ready"],
            "building": STATE["building"],
            "progress": STATE["progress"],
            "error": STATE["error"],
            "folders": STATE["roots"],
            "recent": recent,
        })


@app.route("/api/clientlog", methods=["POST"])
def api_clientlog():
    data = request.get_json(silent=True) or {}
    print("[window]", str(data.get("msg", ""))[:1500].replace("\n", " | "))
    return jsonify({"ok": True})


@app.route("/api/ping")
def api_ping():
    STATE["last_ping"] = time.time()
    return jsonify({"app": "swipesort", "version": APP_VERSION})


@app.route("/api/pick_folder", methods=["POST"])
def api_pick_folder():
    try:
        path = pick_folder_dialog()
    except Exception as e:
        return jsonify({"ok": False, "error": f"Folder picker unavailable ({e}). Paste the path instead."})
    return jsonify({"ok": True, "path": path})


@app.route("/api/start", methods=["POST"])
def api_start():
    data = request.get_json(silent=True) or {}
    folders = [os.path.normpath(str(f).strip().strip('"')) for f in data.get("folders", []) if str(f).strip()]
    if not folders:
        return jsonify({"ok": False, "error": "Pick at least one folder."}), 400
    missing = [f for f in folders if not os.path.isdir(f)]
    if missing:
        return jsonify({"ok": False, "error": "Folder not found: " + ", ".join(missing)}), 400
    if STATE["building"]:
        return jsonify({"ok": False, "error": "Already scanning, please wait."}), 409
    save_recent(folders)
    start_scan(folders, rescan=bool(data.get("rescan")))
    return jsonify({"ok": True})


@app.route("/api/change_folder", methods=["POST"])
def api_change_folder():
    with LOCK:
        if STATE["building"]:
            return jsonify({"ok": False, "error": "Still scanning."}), 409
        STATE["ready"] = False
        STATE["items"], STATE["by_id"], STATE["history"], STATE["roots"] = [], {}, [], []
    return jsonify({"ok": True})


@app.route("/api/shutdown", methods=["POST"])
def api_shutdown():
    threading.Timer(0.3, lambda: os._exit(0)).start()
    return jsonify({"ok": True})


def _idle_watchdog():
    while True:
        time.sleep(15)
        if time.time() - STATE["last_ping"] > IDLE_SHUTDOWN_SECONDS and not STATE["building"]:
            print("[exit] app window closed - stopping server")
            os._exit(0)


@app.route("/api/stats")
def api_stats():
    with LOCK:
        total = len(STATE["items"])
        current_ids = STATE["by_id"]
        decided = STATE["decisions"]
        kept = sum(1 for iid, v in decided.items() if iid in current_ids and v == "keep")
        deleted = sum(1 for iid, v in decided.items() if iid in current_ids and v == "delete")
        moved = sum(1 for iid, v in decided.items()
                    if iid in current_ids and isinstance(v, str) and v.startswith("move:"))
        pending = total - kept - deleted - moved
        roots = list(STATE["roots"])
    disk = _live_disk_counts(roots) if roots else {"in_folder": 0, "in_trash": 0,
                                                    "slot_counts": {k: 0 for k in range(1, SLOT_COUNT + 1)}}
    custom = custom_slot_names()
    slots = [{"n": k, "name": slot_name(k), "named": bool(custom[k - 1]),
              "count": disk["slot_counts"].get(k, 0)} for k in range(1, SLOT_COUNT + 1)]
    return jsonify({"total": total, "kept": kept, "deleted": deleted, "moved": moved, "pending": pending,
                    "in_folder": disk["in_folder"], "in_trash": disk["in_trash"], "slots": slots,
                    "look": dict(STATE["look"])})


@app.route("/api/look")
def api_look():
    return jsonify(dict(STATE["look"]))


@app.route("/api/queue")
def api_queue():
    n = int(request.args.get("n", 5))
    with LOCK:
        out = []
        for it in STATE["items"]:
            if is_decided(STATE["decisions"].get(it["id"])):
                continue
            out.append({
                "id": it["id"],
                "kind": it["kind"],
                "ext": it["ext"],
                "source": it["source"],
                "date": it["date"],
                "size": it["size"],
                "exact_dup_count": it.get("exact_dup_count", 0),
                "similar_count": it.get("similar_count", 0),
                "look_count": it.get("look_n", 0),
                "look_best": bool(it.get("look_best")),
            })
            if len(out) >= n:
                break
        return jsonify({"items": out})


def current_path(it):
    if os.path.exists(it["path"]):
        return it["path"]
    for cand in (it.get("moved_to"), it.get("trashed_to"), str(_expected_trash_path(it))):
        if cand and os.path.exists(cand):
            return cand
    return None


def _get_item(item_id):
    with LOCK:
        it = STATE["by_id"].get(item_id)
    if not it:
        abort(404)
    return it


@app.route("/api/media/<item_id>")
def api_media(item_id):
    it = _get_item(item_id)
    path = current_path(it)
    if not path:
        abort(404)
    mimetype, _ = mimetypes.guess_type(path)
    return send_file(path, mimetype=mimetype, conditional=True)


def _resized(item_id, max_side, tag):
    it = _get_item(item_id)
    if it["kind"] != "image" or not PIL_OK:
        return api_media(item_id)
    cache_path = THUMB_CACHE_DIR / f"{item_id}_{tag}.jpg"
    if not cache_path.exists():
        path = current_path(it)
        if not path:
            abort(404)
        try:
            with Image.open(path) as im:
                im = ImageOps.exif_transpose(im).convert("RGB")
                im.thumbnail((max_side, max_side), Image.LANCZOS)
                im.save(cache_path, "JPEG", quality=85 if max_side > 600 else 78)
        except Exception:
            return api_media(item_id)
    return send_file(cache_path, mimetype="image/jpeg", conditional=True, max_age=86400)


@app.route("/api/preview/<item_id>")
def api_preview(item_id):
    return _resized(item_id, 1600, "p2")


@app.route("/api/thumb/<item_id>")
def api_thumb(item_id):
    return _resized(item_id, 360, "t1")


@app.route("/api/neighbors")
def api_neighbors():
    n_before = max(0, min(int(request.args.get("before", 4)), RAIL_MAX))
    n_after = max(0, min(int(request.args.get("after", 4)), RAIL_MAX))
    parked = set(p for p in request.args.get("parked", "").split(",") if p)
    with LOCK:
        items, dec = STATE["items"], STATE["decisions"]

        def is_pending(it):
            return not is_decided(dec.get(it["id"])) and it["id"] not in parked

        cur_idx = next((i for i, it in enumerate(items) if is_pending(it)), None)
        if cur_idx is None:
            after, cur = [], None
        else:
            cur = items[cur_idx]
            before = None
            after = []
            for it in items[cur_idx + 1:]:
                if len(after) >= n_after:
                    break
                if is_pending(it):
                    after.append(it)

        if n_before:
            recent, seen = [], set()
            for entry in reversed(STATE["history"]):
                for e in reversed(entry):
                    iid = e["id"]
                    if iid in seen:
                        continue
                    seen.add(iid)
                    if is_decided(dec.get(iid)) and iid in STATE["by_id"]:
                        recent.append(STATE["by_id"][iid])
                    if len(recent) >= n_before:
                        break
                if len(recent) >= n_before:
                    break
            stop = cur_idx if cur_idx is not None else len(items)
            for it in reversed(items[:stop]):
                if len(recent) >= n_before:
                    break
                if it["id"] not in seen and is_decided(dec.get(it["id"])):
                    seen.add(it["id"])
                    recent.append(it)
            before = list(reversed(recent))
        else:
            before = []

        def pack(it):
            match = None
            if cur is not None:
                if it.get("phash") and it["phash"] == cur.get("phash"):
                    match = "exact"
                elif it.get("_comp") is not None and it.get("_comp") == cur.get("_comp"):
                    match = "look"
                elif it.get("ahash") is not None and it.get("ahash") == cur.get("ahash"):
                    match = "similar"
            st = dec.get(it["id"], "pending")
            slot_k = int(st.split(":")[1]) if st.startswith("move:") else None
            return {"id": it["id"], "kind": it["kind"], "date": it["date"],
                    "status": "move" if slot_k else st, "slot": slot_k, "match": match,
                    "size": it.get("size"), "best": bool(it.get("look_best"))}

        return jsonify({"current": cur["id"] if cur else None,
                        "before": [pack(it) for it in before],
                        "after": [pack(it) for it in after]})


def _expected_trash_path(it):
    src = Path(it["path"])
    try:
        rel = src.relative_to(it["root"])
    except ValueError:
        rel = Path(src.name)
    return Path(it["root"]) / TRASH_DIRNAME / rel


def _apply(it, target):
    iid = it["id"]
    prev = STATE["decisions"].get(iid, "pending")
    original = Path(it["path"])
    where = current_path(it)
    if target == "delete" or str(target).startswith("move:"):
        if where is None:
            raise OSError(f"{original.name} no longer exists at its expected location")
        if target == "delete":
            dest, key, other = _expected_trash_path(it), "trashed_to", "moved_to"
        else:
            dest, key, other = _slot_dest(it, int(str(target).split(":")[1])), "moved_to", "trashed_to"
        if Path(where) != dest:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                dest = dest.with_name(dest.stem + f"_{iid}" + dest.suffix)
            Path(where).rename(dest)
        it[key] = str(dest)
        it.pop(other, None)
    else:
        if where and Path(where) != original:
            original.parent.mkdir(parents=True, exist_ok=True)
            Path(where).rename(original)
        it.pop("trashed_to", None)
        it.pop("moved_to", None)
    if target == "pending":
        STATE["decisions"].pop(iid, None)
    else:
        STATE["decisions"][iid] = target
    return prev


def _normalize_history(hist):
    out = []
    for h in hist:
        if isinstance(h, str):
            h = [{"id": h, "prev": "pending"}]
        if isinstance(h, list) and all(isinstance(x, dict) and x.get("id") in STATE["by_id"] for x in h):
            out.append(h)
    return out


@app.route("/api/decide", methods=["POST"])
def api_decide():
    data = request.get_json(silent=True) or {}
    wanted = data.get("decisions") or [{"id": data.get("id"), "action": data.get("action")}]
    if not all(valid_action(d.get("action")) for d in wanted):
        return jsonify({"ok": False, "error": "bad action"}), 400
    with LOCK:
        items = []
        for d in wanted:
            it = STATE["by_id"].get(d.get("id"))
            if not it:
                return jsonify({"ok": False, "error": "unknown id"}), 404
            items.append((it, d["action"]))
        entry = []
        try:
            for it, action in items:
                if STATE["decisions"].get(it["id"], "pending") == action:
                    continue
                entry.append({"id": it["id"], "prev": _apply(it, action)})
        except OSError as e:
            for e_ in reversed(entry):
                try:
                    _apply(STATE["by_id"][e_["id"]], e_["prev"])
                except OSError:
                    pass
            save_decisions()
            return jsonify({"ok": False, "error": str(e)}), 500
        if entry:
            STATE["history"].append(entry)
            save_decisions()
    return jsonify({"ok": True})


@app.route("/api/undo", methods=["POST"])
def api_undo():
    with LOCK:
        if not STATE["history"]:
            return jsonify({"ok": False, "error": "nothing to undo"})
        entry = STATE["history"].pop()
        failed = []
        for e in reversed(entry):
            it = STATE["by_id"].get(e["id"])
            if it:
                try:
                    _apply(it, e["prev"])
                except OSError as ex:
                    failed.append({"id": e["id"], "error": str(ex)})
        save_decisions()
        if failed:
            return jsonify({
                "ok": False,
                "error": f"{len(failed)} file(s) couldn't be restored - "
                         f"they may have been moved or deleted outside the app.",
                "failed": failed,
            }), 500
        return jsonify({"ok": True, "ids": [e["id"] for e in entry]})


@app.route("/api/slot_name", methods=["POST"])
def api_slot_name():
    data = request.get_json(silent=True) or {}
    try:
        k = int(data.get("n"))
    except (TypeError, ValueError):
        k = 0
    if not 1 <= k <= SLOT_COUNT:
        return jsonify({"ok": False, "error": "bad slot"}), 400
    raw = str(data.get("name") or "").strip()
    if raw:
        err = _validate_slot_name(raw, k)
        if err:
            return jsonify({"ok": False, "error": err}), 400
    new = raw or f"Folder{k}"
    with LOCK:
        old = slot_name(k)
        roots = list(STATE["roots"])
        renames = []
        if new != old:
            for root in roots:
                src, dst = Path(root) / old, Path(root) / new
                if src.exists() and dst.exists() and old.lower() != new.lower():
                    return jsonify({"ok": False,
                                    "error": f"A folder named \"{new}\" already exists there."}), 400
        try:
            for root in roots:
                src, dst = Path(root) / old, Path(root) / new
                if new != old and src.exists():
                    src.rename(dst)
                    renames.append((src, dst))
                if raw:
                    dst.mkdir(exist_ok=True)
        except OSError as e:
            for src, dst in reversed(renames):
                try:
                    dst.rename(src)
                except OSError:
                    pass
            return jsonify({"ok": False, "error": f"Couldn't create or rename the folder: {e}"}), 500
        cfg = load_config()
        slots = list(cfg.get("slots") or [])
        slots += [""] * (SLOT_COUNT - len(slots))
        slots[k - 1] = raw
        cfg["slots"] = slots[:SLOT_COUNT]
        CONFIG_PATH.write_text(json.dumps(cfg, indent=2))
        if new != old:
            for it in STATE["items"]:
                if STATE["decisions"].get(it["id"]) == f"move:{k}" and it.get("moved_to"):
                    it["moved_to"] = str(Path(it["root"]) / new / Path(it["moved_to"]).name)
    return jsonify({"ok": True, "name": new})


@app.route("/api/info/<item_id>")
def api_info(item_id):
    it = _get_item(item_id)
    path = current_path(it)
    w = h = None
    if path and it["kind"] == "image" and PIL_OK:
        try:
            with Image.open(path) as im:
                w, h = im.size
                if im.getexif().get(0x0112) in (5, 6, 7, 8):
                    w, h = h, w
        except Exception:
            pass
    with LOCK:
        status = STATE["decisions"].get(item_id, "pending")
    return jsonify({"id": item_id, "name": os.path.basename(it["path"]), "kind": it["kind"],
                    "date": it["date"], "size": os.path.getsize(path) if path else it["size"],
                    "width": w, "height": h, "status": status,
                    "phash": it.get("phash"),
                    "ahash": None if it.get("ahash") is None else str(it["ahash"])})


def serve(port=5000, folders=None, rescan=False, watchdog=False):
    if folders:
        missing = [f for f in folders if not os.path.isdir(f)]
        if missing:
            print("Folder not found:", ", ".join(missing))
            sys.exit(1)
        save_recent([os.path.normpath(f) for f in folders])
        start_scan(folders, rescan=rescan)
    if watchdog:
        STATE["last_ping"] = time.time() + 60
        threading.Thread(target=_idle_watchdog, daemon=True).start()
    print(f"Open http://127.0.0.1:{port} in your browser.")
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)


def main():
    parser = argparse.ArgumentParser(description="Photo/Video Swipe Sorter")
    parser.add_argument("folders", nargs="*", help="Folders to scan (optional - you can also pick them in the app)")
    parser.add_argument("--rescan", action="store_true", help="Rebuild the file index from scratch")
    parser.add_argument("--port", type=int, default=5000)
    args = parser.parse_args()
    serve(port=args.port, folders=args.folders, rescan=args.rescan)


if __name__ == "__main__":
    main()
