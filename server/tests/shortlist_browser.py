"""Run via test_map_directory_search.py with FIXTURE_BROWSER_PYTHON and Chromium."""
import shutil
import sys

from playwright.sync_api import expect, sync_playwright

url = f"http://127.0.0.1:{int(sys.argv[1])}/maps"
with sync_playwright() as playwright:
    browser = playwright.chromium.launch(executable_path=shutil.which("chromium"))
    context = browser.new_context()
    page = context.new_page()
    other = context.new_page()
    other.goto(url)

    def save(ids):
        other.evaluate("ids => localStorage.setItem('the-map.shortlist.v1', JSON.stringify(ids))", ids)

    def saved():
        return other.evaluate("JSON.parse(localStorage.getItem('the-map.shortlist.v1'))")

    save([1])
    page.route("**/compare?ids=1", lambda route: route.fulfill(status=503), times=2)
    page.goto(url)
    expect(page.locator("#status")).to_contain_text("Could not load")
    expect(page.locator("[data-id='3']")).to_be_disabled()
    assert saved() == [1]
    retry = page.locator("#retry")
    with page.expect_response("**/compare?ids=1"):
        retry.press("Enter")
    expect(retry).to_be_enabled()
    expect(retry).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator("article")).to_have_count(1)
    expect(page.locator("[data-id='3']")).to_be_enabled()
    expect(page.locator("#selection")).to_be_focused()
    page.keyboard.press("Tab")
    expect(page.locator("#copy")).to_be_focused()

    # A delayed retry must not pull focus back from search.
    page.route("**/compare?ids=1", lambda route: route.fulfill(status=503), times=1)
    page.reload()
    expect(retry).to_be_visible()
    search = page.get_by_role("searchbox")

    def move_to_search(route):
        expect(retry).to_have_attribute("aria-disabled", "true")
        search.focus()
        route.continue_()

    page.route("**/compare?ids=1", move_to_search, times=1)
    retry.press("Enter")
    expect(page.locator("article")).to_have_count(1)
    expect(search).to_be_focused()

    # Hold a real response while focus or the saved selection changes.
    page.evaluate("""() => {
        const realFetch = window.fetch;
        window.fetch = async (...args) => {
            const response = await realFetch(...args);
            if (!args[0].endsWith('ids=3')) return response;
            const data = await response.json();
            await new Promise(resolve => { window.release = resolve; document.body.dataset.phase = "held"; });
            setTimeout(() => { document.body.dataset.phase = "done"; }, 0);
            return {ok: true, json: async () => data};
        };
    }""")
    add = page.locator("[data-id='3']")
    for move_focus in (False, True):
        add.press("Enter")
        expect(page.locator("body")).to_have_attribute("data-phase", "held")
        if move_focus:
            search.click()
        page.evaluate("window.release()")
        expect(page.locator("body")).to_have_attribute("data-phase", "done")
        expect(page.locator("article").last).to_contain_text("EchoPlayer")
        assert saved() == [1, 3]
        expect(search if move_focus else add).to_be_focused(timeout=1000)
        add.click()  # Remove before the next case.

    for action in ("add", "restore"):
        page.evaluate("() => { window.release = null; delete document.body.dataset.phase; }")
        if action == "add":
            page.locator("[data-id='3']").click()
        else:
            save([3])
        expect(page.locator("body")).to_have_attribute("data-phase", "held")
        save([1, 4, 5])
        expect(page.locator("article")).to_have_count(3)
        page.evaluate("window.release()")
        expect(page.locator("body")).to_have_attribute("data-phase", "done")
        assert saved() == [1, 4, 5]
        assert page.locator("article").count() == 3
        expect(page.locator("[data-id='3']")).to_be_disabled()

    # Literal text in server-rendered search, JS-created cards and shared HTML.
    save([])
    row = page.locator(".row").filter(has=page.locator("[data-id='8']"))
    row.locator("button").click()
    for target in (row, page.locator("article")):
        expect(target).to_contain_text('<img src=x onerror="alert(2)">')
        expect(target).to_contain_text('<svg onload="alert(1)">')
        expect(target.locator("img,svg")).to_have_count(0)
    page.goto(url + "?ids=8")
    expect(page.locator("article")).to_contain_text('<img src=x onerror="alert(2)">')
    expect(page.locator("article")).to_contain_text('<svg onload="alert(1)">')
    expect(page.locator("img,svg")).to_have_count(0)
    for width in (390, 1200):
        pick = browser.new_page(viewport={"width": width, "height": 840})
        pick.goto(url + "?q=Archive&after=124")
        discover = pick.locator("#discover")
        chosen = pick.locator(".pick button")
        pick.route("**/compare?ids=*", lambda route: route.abort(), times=1)
        discover.press("Enter")
        expect(discover).to_have_text("Retry discovery")
        discover.press("Enter")
        expect(pick.locator("#discovery")).to_contain_text("Map name matches")
        first = chosen.get_attribute("data-id")
        assert 125 <= int(first) <= 129
        discover.press("Space")
        expect(chosen).not_to_have_attribute("data-id", first)
        expect(discover).not_to_have_attribute("aria-busy", "true")
        assert 125 <= int(chosen.get_attribute("data-id")) <= 129
        chosen.press("Enter")
        expect(pick.locator("article h3")).to_have_text(pick.locator(".pick b").inner_text())
        assert pick.evaluate("document.documentElement.scrollWidth <= innerWidth")
        pick.goto(url + "?q=EchoPlayer")
        discover.click()
        expect(pick.locator("#discovery")).to_contain_text("Creator matches")
        expect(pick.locator("#discovery")).to_contain_text("Towers 1")
        pick.route("**/compare?ids=3", lambda route: route.fulfill(json={"maps": []}), times=1)
        discover.click()
        expect(discover).to_be_disabled()
        expect(pick.locator(".row")).to_be_hidden()
        pick.close()
    print("PASS: discovery, retry, pagination, shortlist and stale results at 390 and 1200")
    browser.close()
    print("PASS: retry, late add, late restore, literal catalog text")
