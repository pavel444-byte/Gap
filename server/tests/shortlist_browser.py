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
    page.route("**/compare?ids=1", lambda route: route.fulfill(status=503), times=1)
    page.goto(url)
    expect(page.locator("#status")).to_contain_text("Could not load")
    expect(page.locator("[data-id='3']")).to_be_disabled()
    assert saved() == [1]
    page.locator("#retry").press("Enter")
    expect(page.locator("article")).to_have_count(1)
    expect(page.locator("[data-id='3']")).to_be_enabled()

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
    search = page.get_by_role("searchbox")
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
    browser.close()
    print("PASS: retry, late add, late restore, literal catalog text")
