"""Small official artwork variants. Keep the large original for playback."""

import pytest
import server

url = "https://i.scdn.co/image/Ui1"


def choice(n, key="A"):
    return {"url": url + key, "width": n, "height": n}


def test_uses_smallest_sufficient_variant_without_changing_the_full_size():
    items = [choice(640), choice(320, "B"), choice(300, "C"), choice(64)]
    assert server._grid_image(items) == {"grid_image": url + "C"}
    assert server._first_image_url(items) == url + "A"


@pytest.mark.parametrize(
    "data",
    [
        None,
        [choice(640), choice(64)],
        [dict(choice(300), height=True)],
        [dict(choice(300), url="https://elsewhere.invalid/image/a")],
        [dict(choice(300), url="https://i.scdn.co/image/Square?token=abcd")],
        [{"width": 300, "height": 230, "url": url}],
        ["unexpected"],
        {"url": url},
    ],
)
def test_falls_back_without_making_up_an_image(data):
    assert server._grid_image(data) == {}
