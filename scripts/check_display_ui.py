#!/usr/bin/env python3
"""Optional touch regression checks. Uses an isolated mock, never a real display."""

import argparse
import json
import logging
import os
from pathlib import Path
import tempfile
import threading
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server


def exercise(page, mock, base, capture):
    errors, writes = [], []
    available = False
    offline = False
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_default_timeout(6000)
    unconfirmed = {"/api/idle/play", "/api/library/play"}
    long_copy = {
        "title": "A Beautiful Afternoon Recorded Live at the Symphony Hall",
        "subtitle": "Northbound Quartet and the National Symphony Orchestra",
        "edition_note": "Original vinyl pressing on two translucent discs, with a different running order from the digital edition. Includes two alternate takes recorded live at the end of the second side.",
    }

    def intercept(route):
        req = route.request
        if not req.url.startswith(base + "/"):
            return route.abort()
        path = urlsplit(req.url).path
        if req.method == "POST":
            writes.append(path)
        if path == "/api/backlight" and req.method == "GET" and available:
            return route.fulfill(json={**mock._fake_backlight.status(), "available": True, "error": None})
        if path == "/api/crate" and offline:
            return route.fulfill(status=503, json={"error": "Fixture connection failure"})
        if path in unconfirmed:
            return route.fulfill(status=202, json={
                "status": "unconfirmed", "profile_state": "linked", "profile_epoch": "mock-epoch",
            })
        if path in {"/api/crate", "/api/library/item"}:
            res = route.fetch()
            data = res.json()
            if path == "/api/crate":
                next(s for s in data["sections"] if s["id"] == "vinyls")["items"][0].update(long_copy)
            elif data.get("item"):
                data["item"].update(long_copy)
                if data.get("album_metadata"):
                    data["album_metadata"]["label"] = "Symphony Hall and Atlantic Recording Partners International"
            return route.fulfill(response=res, json=data)
        return route.continue_()

    page.route("**/*", intercept)
    session = page.context.new_cdp_session(page)
    loc, wait = page.locator, page.wait_for_timeout

    def swipe(x, y, dx, dy, duration=200):
        for i in range(5):
            if i:
                wait(duration / 4)
            session.send("Input.dispatchTouchEvent", {
                "type": "touchMove" if i else "touchStart",
                "touchPoints": [{"x": x + i * dx / 4, "y": y + i * dy / 4}],
            })
        session.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})

    def tap(selector):
        loc(selector).first.tap()

    def hit_test(selector):
        assert loc(selector).first.evaluate("""button => {
            const box = button.getBoundingClientRect();
            return [.2,.5,.85].every(k => button.contains(document.elementFromPoint(
                box.left + box.width*k, box.top + box.height/2)));
        }"""), f"Obscured control {selector}"

    def open_display(mode):
        mock.set_mode(mode)
        page.goto(base + "/", wait_until="domcontentloaded")
        wait(1200)  # Let the physical display's art and entry transitions settle.
        assert not errors, errors

    def inventory():
        return json.loads(mock.MOCK_VINYLS.read_text())["albums"]

    def two_lines(route):
        route.fulfill(json={"syncedLyrics": "[00:00]Until the lights turn green\n[02:00]We can hear the city breathe"})

    page.route("**/api/lyrics?*", two_lines)
    open_display("playing")
    expect(loc("#lyric-next")).to_be_visible()
    capture("player")
    assert page.evaluate("""() => {
        const box = id => document.getElementById(id).getBoundingClientRect();
        const nav = document.getElementById("display-nav");
        const surfaces = document.querySelectorAll("#pill, #lyrics-wrap, .skip-btn svg");
        return [...surfaces].every(el => {
            const style = getComputedStyle(el);
            return style.filter === "none" && style.backdropFilter === "none" &&
                style.backgroundColor.startsWith("rgba(") && style.opacity === "1";
        }) && getComputedStyle(nav).backgroundColor === "rgba(0, 0, 0, 0)" &&
            Math.abs(box("pill").bottom - box("display-nav").bottom) < 1;
    }"""), "Glass should be translucent without a live filter or a second tint under the dock"
    for button in ("#pause-btn", "#skip-prev", "#skip-next", "#open-records", "#open-tracks", "#open-controls"):
        hit_test(button)
    assert page.evaluate("""() => {
        const spindle = document.getElementById("spindle").getBoundingClientRect();
        const pause = document.getElementById("pause-btn");
        const x = spindle.x + spindle.width / 2, y = spindle.y + spindle.height / 2;
        const disc = document.getElementById("platter").getBoundingClientRect();
        return Math.hypot(x - 540, y - 540) < 1 && document.elementFromPoint(540, 540) === pause &&
            disc.x === 0 && disc.y === 0 && disc.width === 1080 && disc.height === 1080;
    }"""), "The record and playback target must stay centred at the original scale"
    expect(loc("#viewport.controls-idle")).to_have_count(1, timeout=12000)
    expect(loc("#skip-next")).to_have_css("opacity", "0")
    for selector in ("#display-nav", "#time-row", "#lyric-next"):
        expect(loc(selector)).to_be_hidden()
    expect(loc("#lyric-current")).to_be_visible()
    assert page.evaluate("""() => {
        const lyric = document.querySelector("#lyrics-wrap").getBoundingClientRect();
        const title = document.querySelector("#pill").getBoundingClientRect();
        return lyric.bottom < 200 && title.top > 850 &&
            lyric.width * lyric.height + title.width * title.height < Math.PI * 540 ** 2 * .1;
    }"""), "The sample captions should stay near the rim and cover under 10% of the disc"
    capture("listening")
    page.touchscreen.tap(540, 920)  # Hidden Tracks button should only wake the dock.
    expect(loc("#display-nav")).to_be_visible()
    expect(loc("#time-row")).to_be_visible()
    expect(loc("#tracklist")).to_be_hidden()
    expect(loc("#lyric-next")).to_be_visible()
    page.unroute("**/api/lyrics?*", two_lines)
    expect(loc("#viewport.controls-idle")).to_have_count(1, timeout=12000)
    page.touchscreen.tap(1000, 420)
    wait(350)
    assert "/api/control/next" not in writes, writes
    tap("#open-tracks")
    expect(loc("#tracklist.visible #tl-picker button").first).to_be_visible()
    capture("tracks")
    tap('#tracklist [data-music="library"]')
    expect(loc("#shelf-title")).not_to_be_empty()
    capture("library")
    tap("#explore-find")
    loc("#explore-search").fill("Discover Weekly")
    expect(loc("#search-matches .search-match")).to_have_count(1)
    expect(loc("#search-matches")).to_contain_text("Discover Weekly")
    capture("search")
    loc("#explore-search").fill("The Blue Hour")
    tap("#search-matches .utility-button")
    expect(loc(".vinyl-result button")).to_be_enabled()
    expect(loc("#vinyl-search")).to_have_value("The Blue Hour")
    assert "/api/vinyls" not in writes
    tap("#vinyl-editor-done")
    expect(loc("#explore-search")).to_have_value("The Blue Hour")
    tap("#detail-back")
    tap('[data-section="vinyls"]')
    tap("#explore-more")
    capture("more")
    tap("#explore-mosaic-view")
    expect(loc("#explore-hint")).not_to_be_empty()
    capture("mosaic")
    tap("#explore-more")
    tap("#explore-grid-view")
    expect(loc("#explore-grid button").first).to_be_visible()
    capture("grid")
    tap("#grid-down")
    page.wait_for_function("document.getElementById('explore-grid').scrollTop > 0")
    tap("#grid-up")
    page.wait_for_function("document.getElementById('explore-grid').scrollTop === 0")
    print("Passed dock, Tracks, search, Shelf, Mosaic and Grid")
    before = inventory()
    tap("#explore-add-vinyl")
    loc("#vinyl-search").fill("The Blue Hour")
    capture("keyboard")
    tap("#vinyl-keyboard .touch-key-done")
    tap(".vinyl-result button")
    expect(loc("#vinyl-editor-status")).to_contain_text("Added to Vinyl")
    assert len(inventory()) == len(before) + 1
    tap("#vinyl-editor-done")
    tap("#explore-grid button")
    expect(loc("#detail-play")).to_be_enabled()
    capture("album")
    hit_test("#detail-play")
    hit_test("#detail-queue")
    tap("#detail-info")
    expect(loc("#detail-edition")).to_contain_text("translucent")
    capture("edition")
    tap("#detail-add-vinyl")
    assert len(inventory()) == len(before) + 1
    tap("#confirm-remove")
    expect(loc("#vinyl-undo-button")).to_be_visible()
    assert len(inventory()) == len(before)
    tap("#vinyl-undo-button")
    expect(loc("#vinyl-undo-copy")).to_contain_text("Restored")
    assert inventory()[:len(before)] == before
    print("Passed shared Vinyl add, removal, exact restore and album hit testing")
    tap("#explore-grid button")
    tap("#detail-queue")
    expect(loc("#detail-status")).to_contain_text("queued")
    tap("#detail-play")
    expect(loc("#detail-status")).to_contain_text("Waiting for playback")
    expect(loc("#detail-status")).to_contain_text("Playback not confirmed", timeout=14000)
    assert writes.count("/api/library/play") == 1
    expect(loc("#detail-play")).to_be_enabled()
    unconfirmed.remove("/api/library/play")
    tap("#detail-play")
    expect(loc("#explore-modal")).to_be_hidden(timeout=14000)
    print("Passed queue, unconfirmed play recovery and confirmed play")
    tap("#open-controls")
    expect(loc("#controls-volume-value")).to_have_text("54%")
    expect(loc("#controls-brightness-note")).to_be_visible()
    expect(loc("#controls-brightness-row")).to_be_hidden()
    tap("#controls-close")
    available = True
    tap("#open-controls")
    expect(loc("#controls-brightness-row")).to_be_visible()
    capture("controls")
    volume = "/api/control/volume"
    box = loc("#controls-volume").bounding_box()
    x, y = box["x"], box["y"] + box["height"]/2
    page.touchscreen.tap(x + .95 * box["width"], y)
    wait(400)
    assert volume not in writes, writes
    tap('[data-level="volume"][data-step="5"]')
    expect(loc("#controls-volume-value")).to_have_text("59%")
    wait(450)
    assert writes.count(volume) == 1, writes
    swipe(x + .59 * box["width"], y, -85, 0)
    wait(500)
    assert writes.count(volume) > 1, writes
    assert int(loc("#controls-volume").input_value()) < 59
    tap("#controls-settings")
    expect(loc("#lighting-new")).to_be_enabled()
    expect(loc("#lighting-rows button")).to_have_count(2)
    capture("lights")
    tap("#lighting-rows button")
    capture("tuning")
    tap('#lighting-devices input[name="phase_offset"]:visible')
    expect(loc("#owner-input-dialog")).to_be_visible()
    capture("numbers")
    tap("#owner-input-cancel")
    tap("#owner-back")
    tap("#lighting-enabled")
    tap("#lighting-save")
    expect(loc("#lighting-badge")).to_contain_text("Saved")
    assert json.loads(mock.MOCK_CONFIG.read_text())["wled"]["enabled"] is False
    tap('[aria-controls="library"]')
    capture("people")
    tap('[aria-controls="health"]')
    capture("device")
    tap("#owner-back")
    expect(loc("#controls-modal")).to_be_visible()
    expect(loc("#controls-title")).to_have_text("Needle Drop")
    print("Passed volume protection, deliberate adjustments and Settings navigation")
    page.emulate_media(reduced_motion="no-preference")
    open_display("idle")
    sleeve = loc("#shelf.visible .crate-card.focused")
    expect(sleeve).to_be_visible()
    capture("idle")
    box = sleeve.bounding_box()
    x, y = box["x"] + box["width"]/2, box["y"] + box["height"]/2
    swipe(x, y-110, 0, 220)
    page.touchscreen.tap(x, box["y"]+box["height"]+20)
    wait(400)
    assert "/api/idle/play" not in writes, writes
    page.touchscreen.tap(box["x"] + box["width"] - 35, y)
    expect(loc("#shelf.visible.launching")).to_be_visible()
    capture("starting")
    expect(page.get_by_text("Playback not confirmed", exact=False).first).to_be_visible(timeout=14000)
    expect(sleeve).to_be_visible()
    assert writes.count("/api/idle/play") == 1, writes
    unconfirmed.remove("/api/idle/play")
    page.touchscreen.tap(x, y)
    expect(loc("#shelf.visible")).to_have_count(0, timeout=14000)
    assert writes.count("/api/idle/play") == 2
    open_display("playing")
    offline = True
    page.reload(wait_until="domcontentloaded")
    tap("#open-records")
    expect(loc("#explore-retry")).to_be_visible()
    expect(loc("#explore-connect")).to_be_hidden()
    capture("offline")
    offline = False
    tap("#explore-retry")
    expect(loc("#explore-grid button").first).to_be_visible()
    tap("#explore-more")
    tap("#explore-shelf-view")
    expect(loc("#shelf-title")).not_to_be_empty()
    tap('#explore-shelf [data-side="0"]')
    tap("#detail-info")
    expect(loc("#detail-add-vinyl")).to_have_text("Add to Vinyl")
    tap("#detail-add-vinyl")
    expect(loc("#vinyl-editor-status")).to_contain_text("Added to Vinyl")
    capture("added")
    tap("#vinyl-editor .vinyl-result button")
    expect(loc("#detail-add-vinyl")).to_have_text("Remove from Vinyl")
    assert writes.count("/api/vinyls") == 2
    tap("#explore-close")
    swipe(410, 420, 245, 170)
    wait(300)
    assert "/api/control/previous" not in writes
    swipe(410, 420, 300, 0, 1500)
    wait(600)
    assert writes.count("/api/control/previous") == 1, writes
    assert not errors, errors
    print("Passed idle touch geometry, pending state, retry, offline recovery and swipe directions")

    # A long line on a pale sleeve must leave the whole 45 RPM label clear.
    line = ("Out beyond the last stop on the railway, the afternoon light turns "
            "all the windows to gold and the boats drift slowly out of view")
    lyrics = "[00:10]" + line + "".join(f"\n[01:{i:02d}]Coming up" for i in range(60))
    page.route("**/api/lyrics?*", lambda r: r.fulfill(json={"syncedLyrics": lyrics}))

    def single(route):
        response = route.fetch()
        data = response.json()
        data["display_rpm"] = 45
        data["item"]["album"]["images"] = [{"url": "/static/test-white.svg"}]
        route.fulfill(response=response, json=data)

    page.route("**/api/now-playing", single)
    page.route("**/static/test-white.svg", lambda r: r.fulfill(
        content_type="image/svg+xml",
        body='<svg xmlns="http://www.w3.org/2000/svg" width="1080" height="1080">'
             '<rect width="1080" height="1080" fill="white"/></svg>'))
    open_display("paused")
    expect(loc("#viewport.single #lyric-current")).to_have_text(line)
    expect(loc("#lyrics-wrap .lyric-line")).to_have_count(2)
    assert page.evaluate("""() => {
        const lyric = document.getElementById("lyric-current");
        const box = id => document.getElementById(id).getBoundingClientRect();
        const ring = box("progress-ring-canvas");
        const dock = box("display-nav");
        const fadersClear = ["vol-backing", "bright-backing"].every(id => {
            const halfStroke = parseFloat(getComputedStyle(document.getElementById(id)).strokeWidth) / 2;
            return box(id).left - halfStroke > dock.right || box(id).right + halfStroke < dock.left;
        });
        return fadersClear && lyric.scrollHeight <= lyric.clientHeight && lyric.scrollWidth <= lyric.clientWidth &&
            box("lyrics-wrap").bottom < ring.top && ring.bottom < box("pill").top &&
            box("time-row").bottom < dock.top;
    }"""), "Long lyrics, pressing, track and navigation must fit without overlap"
    capture("long-lyric")
    light_opacity = loc("#viewport").evaluate("el => Number(el.style.getPropertyValue('--glass-opacity'))")
    assert 0 < light_opacity < 1
    page.route("**/static/test-white.svg", lambda r: r.fulfill(
        content_type="image/svg+xml",
        body='<svg xmlns="http://www.w3.org/2000/svg" width="1080" height="1080">'
             '<rect width="1080" height="1080" fill="white"/><rect width="540" height="1080"/></svg>'))
    page.route("**/api/lyrics?*", lambda r: r.fulfill(json={"syncedLyrics": ""}))
    open_display("paused")
    expect(loc("#lyrics-status")).to_contain_text("No synced lyrics")
    expect(loc("#lyrics-wrap")).to_be_hidden()
    mixed_opacity = loc("#viewport").evaluate("el => Number(el.style.getPropertyValue('--glass-opacity'))")
    assert light_opacity < mixed_opacity < 1, "High-contrast artwork needs a denser tint"
    assert not errors, errors
    print("Passed 45 RPM player, long lyrics and missing lyrics")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path, help="Optional directory for 1080px captures")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="display-test-") as tmp, sync_playwright() as pw:
        tempfile.tempdir = tmp
        os.environ.pop("MOCK_VINYLS_CATALOG", None)
        os.environ["WLED_STATUS_FILE"] = str(Path(tmp) / "light-status.json")
        import run_mock_display as mock

        mock.server.update_config(lambda cfg: cfg.update(wled={"enabled": True, "devices": [
            {"name": "Listening room", "host": "lounge.local", "pixel_count": 60, "brightness": .8},
            {"name": "Desk", "host": "desk.local", "pixel_count": 46, "brightness": .5},
        ]}))
        logging.getLogger("werkzeug").setLevel(logging.ERROR)
        httpd = make_server("127.0.0.1", 0, mock.server.app, threaded=True)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            browser = pw.chromium.launch(args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
            page = browser.new_page(viewport={"width": 1080, "height": 1080}, has_touch=True, reduced_motion="reduce")

            def capture(name):
                if args.screenshots:
                    page.wait_for_timeout(350)
                    page.screenshot(path=args.screenshots / (name + ".jpg"), quality=93)

            try:
                exercise(page, mock, f"http://127.0.0.1:{httpd.server_port}", capture)
            except Exception:
                capture("failure")
                raise
            finally:
                browser.close()
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join()


if __name__ == "__main__":
    main()
