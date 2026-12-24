import pytest

from ratchet import actions


class FakePage:
    def __init__(self, missing=()):
        self.calls, self.missing = [], set(missing)

    def wait_for_selector(self, sel, **kw):
        self.calls.append(("wait_for", sel, kw["state"]))
        if sel in self.missing:
            raise TimeoutError(sel)

    def click(self, sel, **kw):
        self.calls.append(("click", sel))
        if sel in self.missing:
            raise TimeoutError(sel)

    def evaluate(self, js):
        self.calls.append(("evaluate",))

    def wait_for_timeout(self, ms):
        self.calls.append(("pause", ms))


def test_validate_accepts_each_kind_and_copies():
    src = [{"wait_for": ".row"}, {"click": "#more"}, {"scroll": 2}, {"wait": 300}]
    out = actions.validate(src)
    assert out == src and out[0] is not src[0]
    assert actions.validate(None) == []


@pytest.mark.parametrize("bad", [
    {"hover": ".x"}, {"click": ""}, {"scroll": -1}, {"scroll": True},
    {"scroll": actions.MAX_SCROLLS + 1}, {"wait": actions.MAX_WAIT_MS + 1},
    {"wait": "5"}, {"click": ".a", "scroll": 1}, "scroll",
])
def test_validate_rejects_bad_steps(bad):
    with pytest.raises(ValueError):
        actions.validate([bad])


def test_run_applies_steps_in_order():
    page = FakePage()
    failed = actions.run(page, actions.validate(
        [{"wait_for": ".row"}, {"click": "#more"}, {"scroll": 2}, {"wait": 50}]))
    assert failed == []
    assert page.calls == [
        ("wait_for", ".row", "visible"), ("click", "#more"),
        ("evaluate",), ("pause", actions.SCROLL_PAUSE_MS),
        ("evaluate",), ("pause", actions.SCROLL_PAUSE_MS),
        ("pause", 50),
    ]


def test_a_failed_step_is_reported_and_the_rest_still_run():
    page = FakePage(missing={"#gone"})
    failed = actions.run(page, actions.validate([{"click": "#gone"}, {"wait": 10}]))
    assert failed == ["click='#gone': TimeoutError"]
    assert page.calls[-1] == ("pause", 10)
