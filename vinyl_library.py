"""Load the physical record collection without Spotify calls on the browse path."""

import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import date

MAX_CATALOG_BYTES = 512 * 1024
MAX_VINYLS = 250
MAX_GRID_BYTES = 128 * 1024
GRID_TTL_SECONDS = 7 * 24 * 60 * 60
SPOTIFY_COVER = re.compile(r"https://i\.scdn\.co/image/[A-Za-z0-9]{1,192}\Z")
ALBUM_URI = re.compile(r"spotify:album:[A-Za-z0-9]{22}\Z")
_catalog_write_lock = threading.RLock()


class VinylValidationError(ValueError):
    """An album supplied for addition does not satisfy the catalog schema."""


class VinylCatalogError(ValueError):
    """The existing catalog cannot safely accept an addition."""


def grid_key(album):
    """Bind a disposable variant to both an exact edition and its current artwork."""
    uri, image = album.get("uri"), album.get("image")
    if (isinstance(uri, str) and ALBUM_URI.fullmatch(uri)
            and isinstance(image, str) and SPOTIFY_COVER.fullmatch(image)):
        return hashlib.sha256((uri + "\0" + image).encode("ascii")).hexdigest()
    return None


def _grid_path(path):
    return os.path.realpath(os.fsdecode(path)) + ".longplay-grid.json"


def _read_grid(path):
    target = _grid_path(path)
    try:
        if not stat.S_ISREG(os.lstat(target).st_mode):
            return {}
        with open(target, "rb") as source:
            raw = source.read(MAX_GRID_BYTES + 1)
        if len(raw) > MAX_GRID_BYTES:
            return {}
        cache = json.loads(raw, object_pairs_hook=_unique_json_object)
    except (OSError, ValueError, UnicodeError, RecursionError):
        return {}
    if not isinstance(cache, dict) or len(cache) > MAX_VINYLS:
        return {}
    now = int(time.time())
    result = {}
    for key, value in cache.items():
        if not re.fullmatch(r"[0-9a-f]{64}", key) or not isinstance(value, dict):
            continue
        url, expires = value.get("url"), value.get("expires")
        if (isinstance(url, str) and SPOTIFY_COVER.fullmatch(url)
                and type(expires) is int and now < expires <= now + GRID_TTL_SECONDS):
            result[key] = {"url": url, "expires": expires}
    return result


def cache_grid_images(path, updates):
    """Merge confirmed URLs with a fresh inventory under the catalog lock.

    Recheck each key after network reads. Only the optional index is replaced.
    """
    target = _grid_path(path)
    with _edit_albums(path) as albums:
        current = _read_grid(path)
        merged = {}
        expires = int(time.time()) + GRID_TTL_SECONDS
        for album in albums:
            key = grid_key(album)
            if not key:
                continue
            url = updates.get(key)
            if isinstance(url, str) and SPOTIFY_COVER.fullmatch(url) and url != album["image"]:
                merged[key] = {"url": url, "expires": expires}
            elif key in current and current[key]["url"] != album["image"]:
                merged[key] = current[key]
        if merged != current:
            if os.path.lexists(target) and not stat.S_ISREG(os.lstat(target).st_mode):
                raise OSError("Grid cache is not a regular file")
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", dir=os.path.dirname(target),
                                                 prefix=".vinyl-grid-", delete=False) as out:
                    temporary = out.name
                    json.dump(merged, out, separators=(",", ":"))
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(temporary, target)
                temporary = None
            finally:
                if temporary is not None:
                    os.unlink(temporary)
        return sum(merged[key]["url"] == url for key, url in updates.items() if key in merged)


def grid_plan(path):
    """Explicit refresh can renew a cover early. Repeated taps skip today's checks."""
    grid = _read_grid(path)
    items = load_vinyls(path, grid=grid)
    eligible = [item for item in items if grid_key(item)]
    expires = [grid[grid_key(item)]["expires"] for item in eligible if item.get("grid_image")]
    cutoff = time.time() + GRID_TTL_SECONDS - 24 * 60 * 60
    pending = [
        item for item in eligible
        if not item.get("grid_image") or grid[grid_key(item)]["expires"] <= cutoff
    ]
    return {
        "total": len(items), "eligible": len(eligible), "ready": len(expires),
        "expires_at": min(expires, default=None), "pending": len(pending),
    }, pending


def with_grid_covers(path, payload):
    """Overlay the local index even for a crate built before a refresh or expiry.

    Preserve the cached profile, row order, selection and all original covers.
    """
    sections = []
    for section in payload.get("sections", []):
        if section.get("id") == "vinyls":
            grid = _read_grid(path)
            items = []
            for old in section.get("items", []):
                item = dict(old)
                item.pop("grid_image", None)
                _attach_grid(item, grid)
                items.append(item)
            section = dict(section, items=items)
        sections.append(section)
    return dict(payload, sections=sections)


def _attach_grid(item, grid):
    cover = grid.get(grid_key(item), {}).get("url")
    if cover and cover != item.get("image"):
        item["grid_image"] = cover


def load_vinyls(path, *, grid=None):
    """Return verified album mappings only; keep import notes out of the UI."""
    try:
        with open(path, "rb") as source:
            raw = source.read(MAX_CATALOG_BYTES + 1)
        if len(raw) > MAX_CATALOG_BYTES:
            return []
        data = json.loads(raw)
    except (OSError, ValueError, UnicodeError):
        return []
    albums = data.get("albums") if isinstance(data, dict) else None
    if not isinstance(albums, list):
        return []

    if grid is None:
        grid = _read_grid(path)
    items, seen = [], set()
    for album in albums[:MAX_VINYLS]:
        if not isinstance(album, dict):
            continue
        uri = album.get("uri")
        title, artist = album.get("title"), album.get("subtitle")
        if not isinstance(uri, str) or not ALBUM_URI.fullmatch(uri) or uri in seen:
            continue
        if not isinstance(title, str) or not title.strip() or not isinstance(artist, str):
            continue
        seen.add(uri)
        image = album.get("image")
        item = {
            "id": "vinyl-" + uri.rsplit(":", 1)[-1],
            "uri": uri,
            "title": title.strip()[:500],
            "subtitle": artist.strip()[:500],
            "image": image if isinstance(image, str) and image.startswith(("https://i.scdn.co/image/", "/static/")) else "",
            "accent": "#d8b96a",
            "type": "album",
        }
        _attach_grid(item, grid)
        if album.get("availability") == "unavailable":
            item["playable"] = False
            note = album.get("availability_note")
            item["availability_note"] = note[:500] if isinstance(note, str) else "This album is unavailable on Spotify."
        if isinstance(album.get("edition_note"), str):
            item["edition_note"] = album["edition_note"][:500]
        items.append(item)
    return items


def _album_text(value, field, maximum=500):
    if not isinstance(value, str) or not value.strip():
        raise VinylValidationError(f"{field} must be a non-empty string")
    value = value.strip()
    if len(value) > maximum or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise VinylValidationError(f"{field} must contain at most {maximum} printable characters")
    return value


def _album_image(value):
    if not isinstance(value, str):
        raise VinylValidationError("image must be a string")
    if not value:
        return ""
    if len(value) > 2048:
        raise VinylValidationError("image is too long")
    if re.fullmatch(r"https://i\.scdn\.co/image/[A-Za-z0-9]+", value):
        return value
    if value.startswith("/static/") and re.fullmatch(r"/static/[A-Za-z0-9._/-]+", value):
        if all(part not in ("", ".", "..") for part in value[len("/static/"):].split("/")):
            return value
    raise VinylValidationError("image must be a Spotify artwork URL or local static asset")


def _album_release_date(value, field, partial=False):
    if not isinstance(value, str):
        raise VinylValidationError(f"{field} must be a date string")
    if partial and re.fullmatch(r"[0-9]{4}", value):
        candidate = value + "-01-01"
    elif partial and re.fullmatch(r"[0-9]{4}-[0-9]{2}", value):
        candidate = value + "-01"
    elif re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        candidate = value
    else:
        raise VinylValidationError(f"{field} must be an ISO date")
    try:
        date.fromisoformat(candidate)
    except ValueError as error:
        raise VinylValidationError(f"{field} must be a valid date") from error
    return value


def _new_vinyl_entry(album):
    """Whitelist the new server-verified entry; never copy token/raw payload fields."""
    if not isinstance(album, dict):
        raise VinylValidationError("album must be an object")
    uri = album.get("uri")
    if not isinstance(uri, str) or not ALBUM_URI.fullmatch(uri):
        raise VinylValidationError("uri must identify a Spotify album with a 22-character ID")
    entry = {
        "id": "vinyl-" + uri.rsplit(":", 1)[-1],
        "uri": uri,
        "title": _album_text(album.get("title"), "title"),
        "subtitle": _album_text(album.get("subtitle"), "subtitle"),
        "image": _album_image(album.get("image", "")),
    }
    for field in ("spotify_title", "edition_note", "availability_note"):
        if field in album:
            entry[field] = _album_text(album[field], field)
    if "spotify_artists" in album:
        artists = album["spotify_artists"]
        if not isinstance(artists, list) or not 1 <= len(artists) <= 50:
            raise VinylValidationError("spotify_artists must contain 1–50 artist names")
        entry["spotify_artists"] = [_album_text(artist, "spotify_artists") for artist in artists]
    if "spotify_release_date" in album:
        entry["spotify_release_date"] = _album_release_date(album["spotify_release_date"], "spotify_release_date", partial=True)
    if "verified_on" in album:
        entry["verified_on"] = _album_release_date(album["verified_on"], "verified_on")
    if "spotify_total_tracks" in album:
        count = album["spotify_total_tracks"]
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 10000:
            raise VinylValidationError("spotify_total_tracks must be an integer between 1 and 10000")
        entry["spotify_total_tracks"] = count
    if "market" in album:
        market = album["market"]
        if not isinstance(market, str) or not re.fullmatch(r"[A-Z]{2}", market):
            raise VinylValidationError("market must be a two-letter uppercase country code")
        entry["market"] = market
    if "availability" in album:
        if album["availability"] not in ("available", "unavailable"):
            raise VinylValidationError("availability must be available or unavailable")
        entry["availability"] = album["availability"]
    return entry


def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_json_constant(value):
    raise ValueError(f"invalid JSON constant: {value}")


def _catalog_for_update(path):
    try:
        with open(path, "rb") as source:
            raw = source.read(MAX_CATALOG_BYTES + 1)
            mode = stat.S_IMODE(os.fstat(source.fileno()).st_mode)
    except FileNotFoundError:
        return {"version": 1, "title": "Vinyls", "albums": []}, 0o644
    if len(raw) > MAX_CATALOG_BYTES:
        raise VinylCatalogError("Vinyl catalog exceeds the 512 KiB size limit; no changes were made")
    try:
        data = json.loads(raw, object_pairs_hook=_unique_json_object, parse_constant=_reject_json_constant)
    except (ValueError, UnicodeError, RecursionError) as error:
        raise VinylCatalogError("Vinyl catalog is malformed; repair it before adding records") from error
    if not isinstance(data, dict) or not isinstance(data.get("albums"), list) or any(not isinstance(entry, dict) for entry in data["albums"]):
        raise VinylCatalogError("Vinyl catalog must contain an albums list of objects; no changes were made")
    if len(data["albums"]) > MAX_VINYLS:
        raise VinylCatalogError("Vinyl catalog exceeds the 250-record limit; no changes were made")
    return data, mode


def _stored_vinyl_item(entry):
    """Use the existing browse representation without leaking import annotations."""
    uri, title, artist = entry.get("uri"), entry.get("title"), entry.get("subtitle")
    if not isinstance(title, str) or not title.strip() or not isinstance(artist, str):
        raise VinylCatalogError("The existing record has invalid title or artist metadata; repair it before adding it again")
    image = entry.get("image")
    item = {
        "id": "vinyl-" + uri.rsplit(":", 1)[-1],
        "uri": uri,
        "title": title.strip()[:500],
        "subtitle": artist.strip()[:500],
        "image": image if isinstance(image, str) and image.startswith(("https://i.scdn.co/image/", "/static/")) else "",
        "accent": "#d8b96a",
        "type": "album",
    }
    if entry.get("availability") == "unavailable":
        item["playable"] = False
        note = entry.get("availability_note")
        item["availability_note"] = note[:500] if isinstance(note, str) else "This album is unavailable on Spotify."
    if isinstance(entry.get("edition_note"), str):
        item["edition_note"] = entry["edition_note"][:500]
    return item


@contextmanager
def _edit_albums(path):
    """Lock the sidecar across read/modify/replace. Commit list changes only."""
    path = os.path.realpath(os.fspath(path))
    directory = os.path.dirname(path)
    with _catalog_write_lock:
        with open(path + ".lock", "a+b") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                catalog, mode = _catalog_for_update(path)
                original = list(catalog["albums"])
                yield catalog["albums"]
                if catalog["albums"] == original:
                    return
                if len(catalog["albums"]) > MAX_VINYLS:
                    raise VinylCatalogError("Vinyl catalog is full (250 records); no changes were made")
                try:
                    encoded = (json.dumps(catalog, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
                except (ValueError, UnicodeError, RecursionError) as error:
                    raise VinylCatalogError("Vinyl catalog contains invalid metadata; no changes were made") from error
                if len(encoded) > MAX_CATALOG_BYTES:
                    raise VinylCatalogError("This change would exceed the 512 KiB catalog limit; no changes were made")
                temporary = None
                try:
                    with tempfile.NamedTemporaryFile(mode="wb", dir=directory, prefix=".vinyls-", suffix=".tmp", delete=False) as target:
                        temporary = target.name
                        os.fchmod(target.fileno(), mode)
                        target.write(encoded)
                        target.flush()
                        os.fsync(target.fileno())
                    os.replace(temporary, path)
                    temporary = None
                finally:
                    if temporary is not None:
                        try:
                            os.unlink(temporary)
                        except FileNotFoundError:
                            pass
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def add_vinyl(path, album):
    """Add a server-verified record without replacing existing edition notes."""
    entry = _new_vinyl_entry(album)
    with _edit_albums(path) as albums:
        for existing in albums:
            if existing.get("uri") == entry["uri"]:
                return _stored_vinyl_item(existing), False
        albums.append(entry)
        return _stored_vinyl_item(entry), True


def remove_vinyl(path, uri):
    """Return the position and unmodified local entry for a short-lived undo."""
    if not isinstance(uri, str) or not ALBUM_URI.fullmatch(uri):
        raise VinylValidationError("Choose an album from Vinyl.")
    with _edit_albums(path) as albums:
        matches = [i for i, album in enumerate(albums) if album.get("uri") == uri]
        if len(matches) > 1:
            raise VinylCatalogError("That album has duplicate entries. Check the catalogue before removing it.")
        if not matches:
            return None
        index = matches[0]
        return index, albums.pop(index)


def restore_vinyl(path, removed):
    """Only restore an entry previously held by the server, never client data."""
    index, entry = removed
    with _edit_albums(path) as albums:
        if any(album.get("uri") == entry["uri"] for album in albums):
            raise VinylCatalogError("That album was added again. Its newer entry has been kept.")
        albums.insert(index, entry)
