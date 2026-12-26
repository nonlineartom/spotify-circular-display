"""Opt-in panel and shared pressing notes. No new playback service or tokens."""

from collections import OrderedDict
from pathlib import Path
import json
import hashlib
import re
import secrets
import threading

from flask import jsonify, request, render_template

from vinyl_library import (
    ALBUM_URI,
    MAX_VINYLS,
    load_vinyls,
    _catalog_write_lock,
    _unique_json_object,
)

_SETTINGS = {
    "player": ("classic", "longplay"),
    "speed": ("slow", "record", "still"),
    "finish": ("sunburst", "lacquer"),
}
_write_lock = threading.RLock()
_receipts = OrderedDict()
_limit = 512 * 1024


def _file(backend, name):
    return Path(backend.VINYLS_FILE).parent / ("longplay-" + name + ".json")


def _read(path, maximum):
    try:
        with path.open("rb") as f:
            raw = f.read(maximum + 1)
    except FileNotFoundError:
        return {}
    if len(raw) > maximum:
        raise ValueError("Too large")
    data = json.loads(raw, object_pairs_hook=_unique_json_object)
    if not isinstance(data, dict):
        raise ValueError("Invalid object")
    return data


def _preference_patch(data):
    return (
        isinstance(data, dict)
        and bool(data)
        and all(k in _SETTINGS and v in _SETTINGS[k] for k, v in data.items())
    )


def preferences(backend):
    values = {key: options[0] for key, options in _SETTINGS.items()}
    try:
        saved = _read(_file(backend, "panel"), 2048)
        if _preference_patch(saved):
            values.update(saved)
    except (OSError, ValueError, RecursionError):
        pass  # A damaged preference always boots the known, original view.
    return values


def claim_confirmation(key, epoch):
    """One confirmation per button press. Call only inside the album queue lock.

    The short receipt outlives a dropped HTTP reply, not a server restart.
    Classic clients supply no key and retain the existing contract.
    """
    if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{32}", key):
        return False
    pair = (epoch, key)
    if pair in _receipts:
        return False
    _receipts[pair] = None
    while len(_receipts) > 64:
        _receipts.popitem(last=False)
    return True


def _signature(backend, tracks, metadata):
    """Bind the split to a complete, ordered edition without storing track IDs."""
    if not isinstance(metadata, dict) or not isinstance(tracks, list) or not tracks:
        return ""
    if (
        len(tracks) != metadata.get("total_tracks")
        or len(tracks) > backend.MAX_LIBRARY_TRACKS
    ):
        return ""
    order = [t.get("uri") if isinstance(t, dict) else None for t in tracks]
    if any(
        not isinstance(u, str) or not backend.LIBRARY_TRACK_URI.fullmatch(u)
        for u in order
    ):
        return ""
    return hashlib.sha256("\n".join(order).encode()).hexdigest()


def _valid(entry):
    if not isinstance(entry, dict) or set(entry) != {
        "shelf",
        "note",
        "side_b",
        "order",
        "revision",
    }:
        return False
    for key, cap in (("shelf", 18), ("note", 240)):
        text = entry[key]
        if (
            not isinstance(text, str)
            or len(text) > cap
            or any(ord(c) < 32 and c != "\n" for c in text)
        ):
            return False
    return (
        isinstance(entry["order"], str)
        and bool(re.fullmatch("[a-f0-9]{64}", entry["order"]))
        and isinstance(entry["revision"], str)
        and bool(re.fullmatch("[a-f0-9]{24}", entry["revision"]))
        and type(entry["side_b"]) is int
        and 0 <= entry["side_b"] < 500
    )


def _notes(backend):
    data = _read(_file(backend, "pressings"), _limit)
    if len(data) > MAX_VINYLS or not all(
        ALBUM_URI.fullmatch(k) and _valid(v) for k, v in data.items()
    ):
        raise ValueError("Unrecognised pressing data")
    return data


def pressing(backend, uri, tracks, metadata):
    if not ALBUM_URI.fullmatch(uri) or not any(
        i["uri"] == uri for i in load_vinyls(backend.VINYLS_FILE)
    ):
        return None
    order = _signature(backend, tracks, metadata)
    try:
        stored = _notes(backend).get(uri)
    except (OSError, ValueError, RecursionError):
        return {"unavailable": True}
    if not stored:
        return {"order": order, "revision": "", "shelf": "", "note": "", "side_b": 0}
    changed = stored["order"] != order or stored["side_b"] >= len(tracks)
    return {
        **stored,
        "order": order,
        "side_b": 0 if changed else stored["side_b"],
        "changed": changed,
    }


def register(app, backend):
    @app.after_request
    def longplay_cache_policy(response):
        if (
            request.path.startswith(("/api/longplay/", "/longplay"))
            or request.path == "/"
        ):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/api/longplay/display")
    @backend.owner_required
    def longplay_display():
        if not backend._backlight_request_is_trusted_local():
            return jsonify(error="Choose the interface on the panel."), 403
        patch = backend._request_json_object()
        if not _preference_patch(patch):
            return jsonify(error="Unknown display setting."), 400
        path = _file(backend, "panel")
        with _write_lock:
            try:
                old = _read(path, 2048)
                if old and not _preference_patch(old):
                    raise ValueError
                backend._atomic_write_json(str(path), {**old, **patch})
            except (OSError, ValueError, RecursionError):
                return jsonify(error="Could not save this display setting."), 503
        return jsonify(preferences(backend))

    @app.get("/longplay/pressings")
    def longplay_pressings():
        # No data in the shell. A phone goes through the existing owner sign-in.
        return render_template(
            "pressings.html", panel=backend._backlight_request_is_trusted_local()
        )

    @app.get("/api/longplay/lengths")
    @backend.owner_required
    def longplay_lengths():
        # Reuse the twelve-hour music metadata cache. No per-album web requests.
        ctx = backend._library_request_context(request.args.get("profile_epoch"))
        if ctx is None:
            return backend._profile_changed_response()
        payload = backend.crate_payload(ctx)
        index = {}
        for section in payload.get("sections", []):
            for item in section.get("items", []):
                uri = item.get("uri", "")
                if (
                    not isinstance(uri, str)
                    or not ALBUM_URI.fullmatch(uri)
                    or uri in index
                    or item.get("playable") is False
                ):
                    continue
                key = uri.rsplit(":", 1)[1]
                rows = backend._album_tracks_cache.get(key)
                if not rows:
                    continue
                metadata = backend._album_metadata_with_tracks(
                    backend._album_cache.get(key), rows
                )
                if metadata.get("duration_ms") and _signature(backend, rows, metadata):
                    index[uri] = metadata["duration_ms"]
        if not backend._crate_context_is_current(ctx):
            return backend._profile_changed_response()
        return jsonify(lengths=index, **backend._public_profile_context(ctx))

    @app.post("/api/longplay/pressing")
    @backend.owner_required
    def longplay_pressing():
        if not backend._rate_limit(12, 60):
            return jsonify(error="Wait a minute before saving again."), 429
        data = backend._request_json_object()
        if not data or set(data) != {
            "profile_epoch",
            "uri",
            "order",
            "revision",
            "shelf",
            "side_b",
            "note",
        }:
            return jsonify(error="Incomplete pressing."), 400
        uri = data["uri"]
        values = {k: data[k] for k in ("shelf", "note", "side_b", "order")}
        values["revision"] = secrets.token_hex(12)
        if (
            not isinstance(uri, str)
            or not ALBUM_URI.fullmatch(uri)
            or not _valid(values)
        ):
            return jsonify(error="Check the shelf, note and side break."), 400
        context = backend._library_request_context(data["profile_epoch"])
        if context is None:
            return backend._profile_changed_response()
        if not any(v["uri"] == uri for v in load_vinyls(backend.VINYLS_FILE)):
            return jsonify(error="This record is no longer in Vinyl."), 409
        tracks, metadata = backend._library_detail_reads(uri.rsplit(":", 1)[1])
        if not tracks or _signature(backend, tracks, metadata) != values["order"]:
            return jsonify(error="Check the track order again before saving."), 409
        if values["side_b"] >= len(tracks):
            return jsonify(error="Choose the first track on the second side."), 400
        # Hold the same locks as a vinyl edit. Never hold them across a network read.
        with (
            backend._crate_build_lock,
            backend._receiver_identity_lock,
            _catalog_write_lock,
            _write_lock,
        ):
            if not backend._crate_context_is_current(context):
                return backend._profile_changed_response()
            if not any(v["uri"] == uri for v in load_vinyls(backend.VINYLS_FILE)):
                return jsonify(error="This record is no longer in Vinyl."), 409
            try:
                records = _notes(backend)
                if records.get(uri, {}).get("revision", "") != data["revision"]:
                    return jsonify(
                        error="Someone edited this pressing. Open it again."
                    ), 409
                values["note"] = values["note"].strip()
                values["shelf"] = values["shelf"].strip()
                if values["note"] or values["shelf"] or values["side_b"]:
                    records[uri] = values
                else:
                    records.pop(uri, None)
                if (
                    len(records) > MAX_VINYLS
                    or len(json.dumps(records, indent=2)) + 1 > _limit
                ):
                    return jsonify(
                        error="The pressing file is full. Nothing changed."
                    ), 409
                backend._atomic_write_json(str(_file(backend, "pressings")), records)
            except (OSError, ValueError, RecursionError):
                return jsonify(
                    error="The pressing file needs attention. Nothing was replaced."
                ), 503
        return jsonify(saved=True, **backend._public_profile_context(context))
