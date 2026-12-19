"""A page left open while the GDS is restarted on the same database, and a stored run read after it."""
import pytest
from playwright.sync_api import expect

from conftest import with_ref
from pages import NO_OP, choose, events_named, flown, open_page, show


@pytest.fixture(scope="module")
def gds(fgds_bin, ref_bin, dictionary, module_out):
    with with_ref(fgds_bin, ref_bin, dictionary, module_out, "--database", f"{module_out}/operator.db") as gds:
        yield gds


@pytest.fixture
def page(browser, gds):
    """A page of the GDS, ready. The test fails when the page had a script error."""
    problems = []
    page = open_page(browser, gds.url, problems)
    yield page
    page.context.close()
    # The browser logs each request a stopped GDS does not answer, and each one refused: no error of the page.
    errors = [problem for problem in problems if not problem.startswith(("Failed to load resource", "WebSocket connection"))]
    assert not errors, errors


def test_a_page_open_across_a_restart_moves_to_the_new_live_run_and_a_stored_run_keeps_its_data_product(page, gds):
    product = gds.downlink_data_product()
    show(page, "data-products")
    expect(page.locator("#products-table tbody tr")).to_have_count(1, timeout=30000)
    show(page, "events")
    expect(page.locator("#notice")).to_be_hidden()
    assert page.locator("#run-select option").all_text_contents()[0].strip() == "Run 1 (live)"
    gds.stop()
    expect(page.locator("#gds-state .badge")).to_have_text("unreachable", timeout=10000)
    gds.start()
    # Run 2 is the live one everywhere: the notice, the selector, the footer, the events, the command sent.
    expect(page.locator("#notice")).to_contain_text("run 1 is over", timeout=30000)
    page.wait_for_selector("body[data-ready=true]")
    expect(page.locator("#run-select option:checked")).to_have_text("Run 2 (live)")
    expect(page.locator("#status")).to_contain_text("Run 2")
    show(page, "commands")
    choose(page, NO_OP)
    page.click("#command-send")
    show(page, "events")
    page.wait_for_function("() => document.querySelector('events-tab').dataset.history === 'loaded'")
    page.wait_for_function("""() => [...document.querySelectorAll('#events-table td[data-col=name]')]
        .some((cell) => cell.textContent.endsWith('NoOpReceived'))""", timeout=30000)
    assert len(events_named(page, "NoOpReceived")) == 1 and [r["run"] for r in flown(gds)] == [2]
    page.click("#notice button")
    expect(page.locator("#notice")).to_be_hidden()
    # The stored run lists the product it indexed.
    page.select_option("#run-select", "1")
    # The page of the stored run, not the one being left.
    expect(page.locator("#stored-run")).to_be_visible()
    page.wait_for_selector("body[data-ready=true]")
    expect(page.locator("#notice")).to_be_hidden()
    show(page, "data-products")
    expect(page.locator("#products-table tbody tr")).to_have_count(1)
    expect(page.locator("#products-table tbody tr")).to_contain_text(product)


def test_a_page_that_shows_a_run_that_is_over_as_live_sends_no_command(page, gds):
    """The page has not yet learned of the restart: the GDS refuses what it sends and the page moves on."""
    live = gds.client.status()["run"]
    sent = len(flown(gds))
    # What the page would do in the instant between a restart and its next request: name the run before.
    page.route("**/api/v1/commands", lambda route: route.continue_(headers={**route.request.headers, "x-fgds-run": str(live - 1)}))
    choose(page, NO_OP)
    page.click("#command-send")
    expect(page.locator("#notice")).to_contain_text("The GDS was restarted", timeout=30000)
    assert len(flown(gds)) == sent
