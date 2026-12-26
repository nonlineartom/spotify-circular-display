"""Run with python3 -m pytest -q tests/owner_browser.py and Playwright Chromium.

Every navigation, asset and API request is fulfilled locally. No Pi, authenticated
session, settings file, Spotify account or lighting hardware is needed.
"""

import os
from pathlib import Path
from urllib.parse import urlsplit

import jinja2
import pytest
from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = jinja2.Environment(
    loader=jinja2.FileSystemLoader(ROOT / "templates"), autoescape=True
)
KIOSK = "http://127.0.0.1"
PHONE = "https://display.test"


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as runtime:
        chromium = runtime.chromium.launch(channel=os.environ.get("PLAYWRIGHT_CHANNEL"))
        yield chromium
        chromium.close()


@pytest.fixture
def ui(browser):
    page = browser.new_page(viewport={"width": 1080, "height": 1080}, has_touch=True)
    page.set_default_timeout(4500)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    state = {
        "overview": {
            "local_kiosk": True, "profile_epoch": "original", "guest_session_hours": 6,
            "oauth": {"pairing_ready": True},
            "account": {"account_id": "a", "kind": "household", "display_name": "Alex", "connected": True},
            "health": {
                "ok": True, "receiver": {"label": "Playing on Pi Display", "available": True, "active": True},
                "lighting": {"enabled": True, "configured_devices": 2}, "configuration": {"ok": True},
            },
        },
        "lights": {
            "enabled": True, "revision": "first",
            "devices": [
                {"name": name, "host": host, "pixel_count": 48, "brightness": level,
                 "phase_offset": 0.12, "reverse": True, "gamma": 1.2}
                for name, host, level in [("Shelf", "shelf.local", .75), ("Desk", "desk.local", .48)]
            ],
            "hue_follow": {"enabled": True, "host": "desk.local", "active": True},
        },
        "posts": [],
    }

    def handle(route):
        request = route.request
        path = urlsplit(request.url).path
        if path.startswith("/static/"):
            asset = ROOT / path[1:]
            assert asset.resolve().is_relative_to((ROOT / "static").resolve())
            return route.fulfill(path=asset)
        if path in ("/owner", "/connect", "/join", "/phone-message"):
            template = TEMPLATES.get_template(path[1:] + ".html")
            html = template.render(guest="guest" in request.url, guest_hours="6",
                                   title="This link has expired or already been used",
                                   message="Create a new link on the display.")
            return route.fulfill(body=html, content_type="text/html")
        if path == "/":
            return route.fulfill(body="Player")
        if request.method == "POST":
            data = request.post_data_json
            state["posts"].append((path, data))
        if path == "/api/owner/overview":
            if state.get("unlocked") is False:
                return route.fulfill(status=401, json={"error": "Owner required"})
            if state.get("offline"):
                return route.fulfill(status=503, json={"error": "Unavailable"})
            return route.fulfill(json=state["overview"])
        if path == "/api/auth/owner":
            state["unlocked"] = True
            return route.fulfill(json={"status": "ok"})
        if path == "/api/auth/status":
            return route.fulfill(json={"profiles": [
                {"account_id": "b", "display_name": "Sam", "kind": "household"},
            ]})
        if path == "/api/auth/pairing":
            return route.fulfill(json={**data, "join_url": PHONE + "/pair/ABCDEF123456",
                                       "expires_in": 600, "pairing_id": "requested"})
        if path == "/api/auth/disconnect":
            return route.fulfill(status=204)
        if path in ("/api/vinyls/covers", "/api/vinyls/covers/refresh"):
            if request.method == "POST":
                state["covers"] = {"checked": 12, "planned": 71, "running": True}
            return route.fulfill(json={
                "total": 71, "eligible": 71, "ready": 0, "pending": 71, "running": False,
                "problem": "", "retry_after": 0, "expires_at": None, **state.get("covers", {}),
            })
        if path == "/api/diagnostics":
            return route.fulfill(json={"wled": {"runtime": {"ok": False, "stale": True}}})
        if path == "/api/wled/status":
            return route.fulfill(json=state["lights"])
        if path == "/api/wled/discovered":
            return route.fulfill(json={"devices": [{"ip": "lamp.local", "name": "Lamp"}]})
        if path == "/api/wled/devices":
            if state.get("reject_save"):
                return route.fulfill(status=503, json={"error": "Service unavailable."})
            if state["lights"]["revision"] != data["revision"]:
                return route.fulfill(status=409, json={"error": "Changed elsewhere"})
            state["lights"].update({**data, "revision": data["revision"] + "-next"})
            return route.fulfill(json={"revision": state["lights"]["revision"]})
        return route.abort()

    page.route("**/*", handle)
    yield page, state
    page.close()
    assert not errors


def test_staged_lights_failure_conflict_and_recovery(ui):
    page, state = ui
    page.goto(KIOSK + "/owner?from=controls#lighting")
    expect(page.locator("#lighting-rows")).to_contain_text("Hue · Active")
    for selector, x in [("#owner-back", 280), ("#owner-close", 800)]:
        box = page.locator(selector).bounding_box()
        assert abs(box["x"] + box["width"] / 2 - x) < 1
        assert abs(box["y"] + box["height"] / 2 - 160) < 1
    page.tap(".switch")
    assert state["posts"] == []
    for exit_button in ("#owner-back", "#owner-close", '[aria-controls="health"]'):
        page.tap(exit_button)
        expect(page.locator("#leave-dialog")).to_be_visible()
        page.tap("#leave-cancel")
    page.tap("#lighting-rows button:first-child")
    page.tap('input[name="brightness"]:visible')
    assert not page.locator('.touch-key[aria-label="Change sign"]').count()
    assert page.locator(".touch-key-done").count() == 1
    for key in ("6", "2", "Done"):
        page.get_by_role("button", name=key, exact=True).tap()
    page.tap("#owner-back")
    state["reject_save"] = True
    page.tap("#lighting-save")
    status = page.locator("#lighting-save-status")
    expect(status).to_contain_text("Service unavailable")
    expect(status).to_be_in_viewport()
    sent = state["posts"][-1][1]
    assert sent["revision"] == "first" and sent["enabled"] is False
    assert sent["devices"][0] == {**state["lights"]["devices"][0], "brightness": .62}
    state["reject_save"] = False
    state["lights"].update(revision="elsewhere", devices=state["lights"]["devices"][:1])
    page.tap("#lighting-save")
    expect(status).to_contain_text("changed elsewhere")
    expect(page.locator("#lighting-save")).to_be_disabled()
    expect(page.locator("#lighting-rows")).to_contain_text("62%")
    page.tap("#lighting-revert")
    expect(page.locator("#lighting-rows button")).to_have_count(1)
    expect(page.locator("#lighting-rows")).to_contain_text("75%")
    page.tap("#lighting-rows button")
    page.get_by_role("button", name="Remove light").tap()
    page.tap("#lighting-save")
    expect(page.locator("#lighting-badge")).to_contain_text("Saved")
    assert state["posts"][-1][1] == {"enabled": False, "devices": [], "revision": "elsewhere"}
    page.tap("#owner-back")
    expect(page).to_have_url(KIOSK + "/?view=controls")


def test_numeric_steps_are_bounded_and_cancelable(ui):
    page, state = ui
    page.goto(KIOSK + "/owner#lighting")
    page.tap("#lighting-rows button:first-child")
    page.tap('input[name="brightness"]:visible')
    for _ in range(6):
        page.tap("#owner-step-up")
    expect(page.locator("#owner-input-value")).to_have_value("100")
    page.tap("#owner-step-down")
    expect(page.locator("#owner-input-value")).to_have_value("95")
    page.tap("#owner-input-cancel")
    expect(page.locator('input[name="brightness"]:visible')).to_have_value("75")
    page.tap('input[name="phase_offset"]:visible')
    page.tap("#owner-step-down")
    expect(page.locator("#owner-input-value")).to_have_value("0.078333")
    page.tap("#owner-step-up")
    page.tap(".touch-key-done")
    expect(page.locator('input[name="phase_offset"]:visible')).to_have_value("0.12")
    expect(page.locator("#lighting-save")).to_be_hidden()
    assert not state["posts"]


def test_discovery_and_visible_validation(ui):
    page, state = ui
    page.goto(KIOSK + "/owner?section=lighting")
    page.tap("#lighting-new")
    page.tap("#lighting-discover")
    page.tap("#discovery-devices button")
    expect(page.locator("#owner-input-dialog")).to_be_hidden()
    page.tap("#lighting-rows button:last-child")
    page.tap('input[name="host"]:visible')
    page.fill("#owner-input-value", "DESK.local")
    page.tap(".touch-key-done")
    page.tap("#lighting-save")
    expect(page.locator("#owner-input-error")).to_contain_text("own IP address")
    assert state["posts"] == []
    page.tap("#owner-input-cancel")
    page.tap("#owner-close")
    page.tap("#leave-discard")
    expect(page).to_have_url(KIOSK + "/")


def test_people_guest_guard_and_named_disconnect(ui):
    page, state = ui
    page.goto(KIOSK + "/owner")
    page.tap("#pairing-guest")
    expect(page.locator("#guest-guide")).to_contain_text("Alex")
    assert state["posts"] == []
    page.tap("#owner-back")
    page.tap("#linked-people button")
    page.tap("#disconnect-show")
    expect(page.locator("#disconnect-confirm-copy")).to_contain_text("Sam")
    expect(page.locator("#disconnect-confirm-copy")).to_contain_text("listening history")
    expect(page.locator("#disconnect-cancel")).to_be_focused()
    page.tap("#disconnect-confirm-button")
    expect(page.locator("#account-result")).to_contain_text("disconnected")
    assert state["posts"] == [("/api/auth/disconnect", {"account_id": "b"})]


@pytest.mark.parametrize("matching", [True, False])
def test_pairing_requires_the_matching_completion_receipt(ui, matching):
    page, state = ui
    state["overview"]["account"] = {}
    page.goto(KIOSK + "/owner")
    page.tap("#pairing-guest")
    qr = page.locator("#pairing-qr svg")
    expect(qr).to_be_visible()
    assert qr.bounding_box()["width"] >= 260
    expect(page.locator("#pairing-description")).to_contain_text("6 hours")
    expect(page.locator("#pairing-copy")).to_be_hidden()
    expect(page.locator("#pairing-open")).to_be_hidden()
    state["overview"].update(profile_epoch="changed",
                             last_linked_pairing_id="requested" if matching else "unrelated",
                             account={"connected": True, "account_id": "c", "kind": "guest"})
    expect(page.locator("#account-result")).to_contain_text(
        "Library linked" if matching else "listener changed", timeout=6500
    )
    expect(qr).to_have_count(0)
    expect(page.locator("#pairing-link")).to_be_empty()


@pytest.mark.parametrize("origin", [KIOSK, PHONE])
def test_vinyl_covers_refresh_can_be_left_and_reopened(ui, origin):
    page, state = ui
    page.clock.install()
    if origin == PHONE:
        page.set_viewport_size({"width": 360, "height": 780})
        state["overview"]["local_kiosk"] = False
    page.goto(origin + "/owner#health")
    button, status = page.locator("#cover-refresh"), page.locator("#cover-status")
    expect(button).to_be_enabled()
    expect(button).to_be_in_viewport()
    expect(status).to_contain_text("71 to check")
    if origin == KIOSK:
        box = button.bounding_box()
        assert all((x - 540)**2 + (y - 540)**2 < 530**2
                   for x in (box["x"], box["x"] + box["width"])
                   for y in (box["y"], box["y"] + box["height"]))
    page.tap("#cover-refresh")
    expect(button).to_be_disabled()
    expect(status).to_contain_text("Checked 12 of 71")
    expect(page.locator("#cover-progress")).to_be_visible()
    page.tap('[aria-controls="library"]')
    state["covers"]["checked"] = 48
    page.tap('[aria-controls="health"]')
    expect(status).to_contain_text("Checked 48 of 71")
    state["covers"] = {"pending": 0, "ready": 71, "expires_at": 1800000000}
    page.clock.fast_forward(3000)
    expect(status).to_contain_text("71 of 71 ready")
    expect(button).to_be_enabled()
    expect(page.locator("#cover-progress")).to_be_hidden()
    assert state["posts"] == [("/api/vinyls/covers/refresh", {"profile_epoch": "original"})]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_vinyl_covers_rate_limit_and_recovery(ui):
    page, state = ui
    page.clock.install()
    state["covers"] = {"ready": 30, "problem": "limited", "retry_after": 40}
    page.goto(KIOSK + "/owner#health")
    expect(page.locator("#cover-status")).to_contain_text("40 s")
    expect(page.locator("#cover-refresh")).to_be_disabled()
    state["covers"]["retry_after"] = 0
    page.clock.fast_forward(11000)
    expect(page.locator("#cover-refresh")).to_be_enabled()
    assert state["posts"] == []


def test_device_health_does_not_hide_stale_checks(ui):
    page, state = ui
    page.goto(KIOSK + "/owner#health")
    expect(page.locator("#health-list")).to_contain_text("Status out of date")
    state["offline"] = True
    page.tap("#health-refresh")
    expect(page.locator("#health-notice")).to_contain_text("Last checked")
    expect(page.locator("#health-notice")).to_be_in_viewport()
    page.tap("#how-to-play")
    page.tap("#back-to-settings")
    expect(page).to_have_url(KIOSK + "/owner#health")


def test_clean_refresh_keeps_newer_lights_and_kiosk_idle_protects_a_draft(ui):
    page, state = ui
    page.clock.install()
    page.goto(KIOSK + "/owner#lighting")
    expect(page.locator("#lighting-rows button")).to_have_count(2)
    page.tap(".switch")
    page.tap(".switch")
    expect(page.locator(".save-bar")).to_be_hidden()
    state["lights"].update(revision="other", devices=state["lights"]["devices"][:1])
    page.clock.fast_forward(31000)
    expect(page.locator("#lighting-rows button")).to_have_count(1)
    page.tap(".switch")
    page.clock.fast_forward(320000)
    expect(page.locator("#lighting-save")).to_be_visible()
    page.tap("#lighting-revert")
    page.clock.fast_forward(320000)
    expect(page).to_have_url(KIOSK + "/")


def test_household_reconnect_keeps_a_way_back_without_disconnect(ui):
    page, state = ui
    page.goto(KIOSK + "/owner")
    page.tap("#account-summary")
    page.tap("#person-reconnect")
    expect(page.locator("#pairing-qr svg")).to_be_visible()
    assert state["posts"] == [
        ("/api/auth/pairing", {"profile_kind": "household", "profile_epoch": "original"})
    ]
    page.tap("#owner-back")
    expect(page.locator("#person-name")).to_have_text("Alex")
    page.tap("#owner-back")
    expect(page.locator("#library")).to_be_visible()


@pytest.mark.parametrize("width,height", [(320, 640), (390, 844)])
def test_phone_owner_and_link_pages(ui, width, height):
    page, state = ui
    state["overview"]["local_kiosk"] = False
    state["unlocked"] = False
    page.set_viewport_size({"width": width, "height": height})
    page.goto(PHONE + "/owner#lighting")
    page.fill("#owner-token", "fixture")
    page.tap("#login-submit")
    page.tap("#lighting-rows button:first-child")
    page.tap('input[name="pixel_count"]:visible')
    expect(page.locator("#owner-input-dialog")).to_be_hidden()
    for path in ("/join", "/join?guest=1", "/connect", "/connect?auth=ok&kind=guest", "/phone-message"):
        page.goto(PHONE + path)
        page.evaluate("document.fonts.ready")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        expect(page.locator("#back-to-player")).not_to_be_visible()
