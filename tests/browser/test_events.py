"""The Events tab against Ref: what arrives, the filters, pause, and the columns."""
from playwright.sync_api import expect

from lib.gds import EVENT
from lib.process import wait_for
from pages import NO_OP, NO_OP_STRING, choose, events_named, rows, run, show, sort_and_hide_columns


def test_a_command_sent_from_the_page_shows_its_events_in_the_severity_colour(page):
    show(page, "commands")
    choose(page, NO_OP)
    page.click("#command-send")
    expect(page.locator("#command-message")).to_contain_text("CMD_NO_OP sent")
    show(page, "events")
    page.wait_for_function("""() => ['NoOpReceived', 'OpCodeCompleted'].every((name) =>
        [...document.querySelectorAll('#events-table td[data-col=name]')].some((cell) => cell.textContent.endsWith(name)))""")
    received = events_named(page, "NoOpReceived")[-1]
    assert received["text"] == "Received a NO-OP command" and received["severity"] == "ACTIVITY_HI", received
    colour = page.eval_on_selector("#events-table tr.sev-ACTIVITY_HI", "(row) => getComputedStyle(row).backgroundColor")
    assert colour == "rgb(128, 177, 211)", colour


def test_each_event_is_shown_once_as_the_record_api_has_it(page, gds):
    run(gds, NO_OP)
    show(page, "events")
    api = [r["seq"] for r in gds.records(EVENT)]
    page.wait_for_function(f"() => document.querySelectorAll('#events-table tbody tr').length === {len(api)}")
    shown = page.eval_on_selector_all("#events-table tbody tr", "all => all.map((row) => row.dataset.row)")
    assert sorted(shown, key=int) == api, "the Events tab repeats or misses a record"


def test_pause_holds_the_table_resume_shows_what_arrived_and_the_filter_narrows_it(page, gds):
    run(gds, NO_OP_STRING, "held")
    show(page, "events")
    api = [r["seq"] for r in gds.records(EVENT)]
    page.wait_for_function(f"() => document.querySelectorAll('#events-table tbody tr').length === {len(api)}")
    page.click("#events-follow")
    gds.send(NO_OP)
    wait_for("the events", lambda: len(gds.records(EVENT)) >= len(api) + 2)
    assert page.locator("#events-table tbody tr").count() == len(api)
    page.click("#events-follow")
    page.wait_for_function(f"() => document.querySelectorAll('#events-table tbody tr').length >= {len(api) + 2}")
    page.fill("#events-filter", "NoOpStringReceived")
    assert {r["name"].split(".")[-1] for r in rows(page, "#events-table")} == {"NoOpStringReceived"}
    page.fill("#events-filter", "")


def test_a_severity_box_and_the_component_list_keep_their_events(page, gds):
    run(gds, NO_OP)
    show(page, "events")
    page.wait_for_function("""() => ['NoOpReceived', 'OpCodeCompleted'].every((name) =>
        [...document.querySelectorAll('#events-table td[data-col=name]')].some((cell) => cell.textContent.endsWith(name)))""")
    severities = lambda: {r["severity"] for r in rows(page, "#events-table")}
    assert {"COMMAND", "ACTIVITY_HI"} <= severities()
    page.uncheck("input[data-severity=COMMAND]")
    assert "COMMAND" not in severities() and "ACTIVITY_HI" in severities()
    assert page.locator("#events-table tr.sev-COMMAND").count() == 0
    expect(page.locator("#events-count")).to_contain_text("filtered from")
    page.check("input[data-severity=COMMAND]")
    page.select_option("#events-component", "CdhCore.cmdDisp")
    names = [r["name"] for r in rows(page, "#events-table")]
    assert names and all(name.startswith("CdhCore.cmdDisp.") for name in names), names
    page.select_option("#events-component", "")


def test_each_column_sorts_by_a_click_on_its_header_and_is_hidden_by_its_box(page, gds):
    run(gds, NO_OP)
    show(page, "events")
    page.wait_for_selector("#events-table tbody tr")
    # Held, so that the rows do not change while they are compared.
    page.click("#events-follow")
    sort_and_hide_columns(page, "events", "events-table", ["time", "ground", "id", "name", "severity", "text"], live=False)
    page.click("#events-follow")
