#!/usr/bin/env python3
"""Offline multi-screen touch tests. Only the private mock can be addressed."""

import argparse
import logging
import os
from pathlib import Path
import tempfile
import threading
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server


def exercise(page, mock, base, picture):
    errors, writes = [], []
    page.set_default_timeout(4750)
    page.on("pageerror", lambda e: errors.append(str(e)))

    def route(r):
        u = urlsplit(r.request.url)
        if u.netloc != urlsplit(base).netloc or u.path.startswith("/api/radio/"):
            errors.append("Block " + u.path)
            return r.abort()
        if r.request.method == "POST":
            writes.append(u.path)
        if u.path == "/api/backlight":
            res = r.fetch()
            return r.fulfill(response=res, json={**res.json(), "available": True})
        return r.continue_()

    page.route("**/*", route)

    def tap(s):
        page.locator(s).first.tap()

    def action(a):
        tap(f'[data-do="{a}"]')

    def view(v):
        page.wait_for_selector(f'[data-view="{v}"]')
        assert not errors, errors

    def until(expr):
        for _ in range(100):
            if page.evaluate(expr):
                return
            page.wait_for_timeout(50)
        raise AssertionError(
            (
                expr,
                page.evaluate(
                    "({view:s.view,level:s.volume, light:s.brightness, pos:s.song?.index, status:document.querySelector('#notice')?.textContent})"
                ),
                errors,
                writes,
            )
        )

    def mode(name):
        mock.set_mode(name)
        page.evaluate("poll()")

    def touch(x, y, dx=0, dy=0, hold=0):
        for i in range(1 if hold else 5):
            cdp.send(
                "Input.dispatchTouchEvent",
                {
                    "type": "touchMove" if i else "touchStart",
                    "touchPoints": [{"x": x + i * dx / 4, "y": y + i * dy / 4}],
                },
            )
            page.wait_for_timeout(hold or 34)
        cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})

    cdp = page.context.new_cdp_session(page)
    mock.set_mode("playing")
    assert page.request.post(
        base + "/api/longplay/display", data={"player": "longplay"}
    ).ok
    page.goto(base + "/")
    view("listen")
    until("catalogue.length>5")
    assert page.evaluate("s.play&&s.song.title.length>0")
    picture("listen")
    touch(475, 479, hold=615)
    view("cue")
    touch(860, 290, 0, 450)
    assert page.evaluate("s.cue>0")
    action("back")
    action("back")
    view("listen")
    tap(".reveal")
    view("deck")
    action("toggle")
    until("!s.play&&!command")
    action("toggle")
    until("s.play&&!command")
    action("room")
    view("room")
    until("s.lightOK")
    action("level:volume:-5")
    until("s.volume===49&&!levelJobs.volume")
    action("level:brightness:-10")
    until("s.brightness===60&&!levelJobs.brightness")
    assert mock._volume == 49 and mock._fake_backlight.active == 60
    action("display")
    action("motion:still")
    until("s.motion==='still'")
    action("finish:lacquer")
    until("s.finish==='lacquer'")
    action("listen")
    assert page.evaluate("spin===null")
    print("Passed hold, cue, pause, resume, levels, speed and finish", flush=True)
    touch(518, 702, 0, -210)
    view("shelf")
    start = page.evaluate("s.index")
    touch(570, 482, -250)
    assert page.evaluate("s.index") == start + 1
    touch(438, 482, 225)
    action("grid")
    view("grid")
    action("search")
    view("search")
    page.keyboard.type("paper")
    until("s.query.toLowerCase()==='paper'")
    action("results")
    view("results")
    tap('[data-do^="detail:"]')
    page.wait_for_selector(".cut")
    action("wheel")
    view("cue")
    action("back")
    tap('[data-do^="add:"]')
    view("stack")
    action("send")
    assert len(mock._queued_uris) == 0
    action("confirm")
    view("stack")
    assert len(mock._queued_uris) == 4
    assert writes.count("/api/library/queue") == 1 and not page.evaluate(
        "s.stack.length"
    )
    action("fit")
    view("fit")
    until("!lengthJob&&choices().length>0")
    action("num:2")
    assert page.evaluate("choices()[0].ids.length===2")
    print(
        "Passed swipe, Grid, Search, Stack, one confirmation, four appends and double bill",
        flush=True,
    )
    action("player")
    view("deck")
    action("browse")
    tap('[data-k="0"]')
    page.wait_for_selector(".cut")
    action("info")
    action("pressing")
    page.wait_for_selector("#shelf")
    picture("pressing")
    tap("#shelf")
    picture("keyboard")
    tap("#keys .touch-key")
    tap("#keys .touch-key-done")
    assert page.locator("#shelf").input_value()
    action_count = writes.count("/api/longplay/pressing")
    tap("#later")
    tap("#later")
    tap("#save")
    expect(page.locator("#status")).to_contain_text("Saved")
    assert writes.count("/api/longplay/pressing") == action_count + 1
    page.reload()
    expect(page.locator("#side")).to_have_value("2")
    page.goto(base + "/?view=records")
    view("shelf")
    tap('[data-k="0"]')
    action("side:1")
    expect(page.locator(".cut").first).to_contain_text("B1")
    assert not writes.count("/api/library/play")
    tap(".cut")
    until("s.view==='listen'&&s.song.index===2&&!command")
    assert writes.count("/api/library/play") == 1
    print(
        "Passed hardware keyboard, shared side marks and B1 play in context", flush=True
    )
    mode("error")
    until("s.offline&&!s.play")
    mode("playing")
    until("!s.offline&&s.play")
    mode("idle")
    view("welcome")
    action("menu")
    action("room")
    action("device")
    action("standby")
    view("standby")
    action("wake")
    view("welcome")
    action("room")
    action("device")
    action("classic")
    action("useClassic")
    page.wait_for_selector("#viewport")
    page.goto(base + "/owner#health")
    tap("#change-interface")
    view("welcome")
    assert not errors, errors
    print(
        "Passed offline recovery, clock, on-screen Classic and reactivation from Settings",
        flush=True,
    )


def exercise_grid(page):
    """Test the production grid with a short final page and intercepted image requests."""
    art = Path(__file__).resolve().parents[1] / "static/longplay/sun.webp"
    seen = []
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def intercept(route):
        req = route.request
        token = urlsplit(req.url).path.split("/")[-1]
        if req.method != "GET" or req.headers.get("referer"):
            errors.append("Unexpected grid image request")
        seen.append(token)
        if token == "small3":
            return route.abort()
        return route.fulfill(path=art, content_type="image/webp")

    page.route("https://i.scdn.co/**", intercept)
    page.wait_for_function("s.epoch && !s.offline && !crateTask")
    page.evaluate(
        """() => {
          const items = Array.from({length:25}, (_, i) => ({
            uri: 'spotify:album:' + String(i+1).padStart(22,'0'),
            title: 'Album ' + i,
            image: 'https://i.scdn.co/image/full' + i,
            grid_image: i % 2 ? 'https://i.scdn.co/image/small' + i : ''
          }));
          // Two original covers on the middle page share a request.
          items[14].image = items[12].image;
          adoptLibrary({sections:[{id:'vinyls',items}]});
          s.group = 'vinyls';
          s.index = 0;
          handle('grid');
        }"""
    )

    def prepared(*expected):
        page.wait_for_function(
            """a => warmedGrid.length === a.length &&
               warmedGrid.every((img,i) => img.complete && img.naturalWidth &&
               img.src.endsWith('/' + a[i]) && img.fetchPriority === 'low')""",
            arg=list(expected),
        )

    def cancelled():
        page.wait_for_timeout(230)
        assert page.evaluate("warmedGrid.length===0")

    six = ("full6", "small7", "full8", "small9", "full10", "small11")
    prepared(*six)
    assert "small3" in seen and "full3" in seen
    assert page.evaluate("catalogue[1].image.endsWith('/full1') && !catalogue[3].gridImage")
    assert "full7" not in seen and "full12" not in seen
    page.locator('[data-do="page:1"]').tap()
    prepared("full12", "small13", "small15", "full16", "small17")
    page.evaluate("handle('page:1');handle('page:1')")
    prepared("full24")
    page.keyboard.press("ArrowLeft")
    prepared(*six)
    page.evaluate("handle('page:-1');handle('page:-1')")
    prepared("full24")
    page.evaluate("handle('page:-1')")
    assert page.locator(".matrix img").count() == 1
    prepared("full18", "small19", "full20", "small21", "full22", "small23")
    # A new visit must default to forward even if the previous turn was back.
    page.evaluate("handle('back');handle('grid')")
    prepared(*six)
    assert page.evaluate(
        """() => {
          const untrusted = ['http://i.scdn.co/image/a', '/static/test', 'https://i.scdn.co/image/a?x',
                             'https://i.scdn.co.example.org/image/a'];
          return untrusted.every(image => !warmableCover({image,groups:['vinyls']})) &&
            !warmableCover({image:'https://i.scdn.co/image/a',groups:['saved']}) &&
            !!warmableCover({image:'https://i.scdn.co/image/a',groups:['recent']});
        }"""
    )
    for network in ({"saveData": True}, {"effectiveType": "2g"}):
        page.evaluate(
            """network => {
              Object.defineProperty(navigator,'connection',{value:network,configurable:true});
              prepareNextGrid();
            }""",
            network,
        )
        cancelled()
    page.evaluate("delete navigator.connection;prepareNextGrid()")
    prepared(*six)
    # A manual refresh on another screen should update the current page in place.
    epoch, state = page.evaluate("[s.epoch, s.profile]")
    update = {
        "profile_epoch": epoch, "profile_state": state,
        "sections": [{"id": "vinyls", "items": [
            {"uri": "spotify:album:" + str(i+1).zfill(22), "title": "Album " + str(i),
             "image": "https://i.scdn.co/image/full" + str(i),
             "grid_image": "https://i.scdn.co/image/fresh" + str(i)}
            for i in range(25)
        ]}],
    }
    reads = []

    def fresh_crate(route):
        reads.append(route.request.method)
        route.fulfill(json=update, headers={"X-Vinyl-Grid": "1"})

    page.route("**/api/crate", fresh_crate)
    page.route("**/api/now-playing", lambda r: r.fulfill(status=204, headers={
        "X-Spotify-Profile-Epoch": epoch, "X-Spotify-Profile-State": state, "X-Vinyl-Grid": "1"
    }))
    page.evaluate("async () => { handle('page:1'); await poll(); await crateTask; }")
    assert page.evaluate("gridRevision === 1 && !crateTask")
    assert page.evaluate("s.view === 'grid' && s.group === 'vinyls' && s.page === 1")
    assert page.evaluate("catalogue[6].image.endsWith('/full6') && catalogue[6].gridImage.endsWith('/fresh6')")
    prepared(*(f"fresh{i}" for i in range(12, 18)))
    page.evaluate("poll()")
    assert reads == ["GET"]
    page.evaluate("window.dispatchEvent(new Event('offline'))")
    cancelled()
    page.evaluate("prepareNextGrid();forgetLibrary()")
    cancelled()
    assert page.evaluate("pageDirection === 1")
    assert not errors, errors
    print("Passed grid reversals, wrap, fallback, deduplication, slow networks and reset", flush=True)



def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--screenshots", type=Path)
    cli.add_argument("--channel")
    opts = cli.parse_args()
    with (
        tempfile.TemporaryDirectory(prefix="longplay-test-") as tmp,
        sync_playwright() as pw,
    ):
        tempfile.tempdir = tmp
        os.environ.pop("MOCK_VINYLS_CATALOG", None)
        os.environ["WLED_STATUS_FILE"] = str(Path(tmp) / "lights.json")
        import run_mock_display as mock

        logging.getLogger("werkzeug").setLevel(logging.ERROR)
        httpd = make_server("127.0.0.1", 0, mock.server.app, threaded=True)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            with pw.chromium.launch(channel=opts.channel) as browser:
                page = browser.new_page(
                    viewport={"width": 1080, "height": 1080}, has_touch=True
                )

                def capture(name):
                    if opts.screenshots:
                        opts.screenshots.mkdir(exist_ok=True, parents=True)
                        page.wait_for_timeout(240)
                        page.screenshot(
                            path=opts.screenshots / (name + ".jpg"), quality=91
                        )

                try:
                    exercise(
                        page, mock, f"http://127.0.0.1:{httpd.server_port}", capture
                    )
                    exercise_grid(page)
                except Exception:
                    capture("failure")
                    raise
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join()


if __name__ == "__main__":
    main()
