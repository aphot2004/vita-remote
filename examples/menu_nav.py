# python style: `test examples/menu_nav.py`; each t.<step>(...) is one reported step, first failure stops the run.
def run(t):
    t.unlock()
    t.btn(keys="down", ms=80)
    t.btn(keys="down", ms=80)
    t.btn(keys="cross", ms=100)
    t.wait(secs=1.5)
    t.screenshot(name="menu")
    t.assert_fps(min=20, secs=2)
    t.assert_no_crash()
