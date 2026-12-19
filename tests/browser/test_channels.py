"""The Channels tab against Ref: values that follow the telemetry, the component list, Edit View, the columns."""
import re
import urllib.parse

from playwright.sync_api import expect

from lib.gds import CHANNEL
from pages import COUNTER, NO_OP, array_channel, counter, rows, run, show, sort_and_hide_columns


def shown(page):
    """The Channels tab, once the values the GDS holds are in the table."""
    show(page, "channels")
    page.wait_for_function("() => document.querySelector('channels-tab').dataset.history === 'loaded'")
    page.wait_for_function(f"""() => [...document.querySelectorAll('#channels-table td[data-col=name]')]
        .some((cell) => cell.textContent === '{COUNTER}')""")


NEWEST = "Math.max(...[...document.querySelectorAll('#channels-table tbody tr')].map((row) => Number(row.dataset.row)))"


def test_a_sample_older_than_a_minute_is_marked_stale_in_its_age_cell(page):
    shown(page)
    age = page.locator(f"#channels-table tr:has(td[data-col=name]:text-is('{COUNTER}')) td[data-col=age] .stale")
    assert age.count() == 0
    page.evaluate("() => { window.realNow = Date.now; Date.now = () => window.realNow() + 120000; }")
    expect(age).to_have_count(1)
    assert "stale" in age.evaluate("(e) => getComputedStyle(e, '::after').content")
    page.evaluate("() => { Date.now = window.realNow; }")
    expect(age).to_have_count(0)


def test_without_display_last_received_a_later_sample_is_still_shown(page):
    """`channels_display_last_received` of the Advanced tab: ticked at first. (A sample with an earlier time is
    not sent by Ref: that part of the rule is not checked here.)"""
    shown(page)
    show(page, "advanced")
    assert page.is_checked("#channels-display-last-received")
    page.uncheck("#channels-display-last-received")
    show(page, "channels")
    seen = page.evaluate(NEWEST)
    page.wait_for_function(f"() => {NEWEST} > {seen}")


def test_values_update_while_the_page_stays_open(page, gds):
    shown(page)
    before = counter(page)
    for _ in range(4):
        run(gds, NO_OP)
    page.wait_for_function(f"""() => [...document.querySelectorAll('#channels-table tbody tr')].some((row) =>
        row.querySelector('[data-col=name]').textContent === '{COUNTER}'
        && Number(row.querySelector('[data-col=value]').textContent) >= {before + 4})""")


def test_the_component_list_keeps_one_component_and_an_array_opens_into_its_members(page, gds):
    shown(page)
    component, array = array_channel(gds)
    page.select_option("#channels-component", component)
    listed = rows(page, "#channels-table")
    assert listed and all(r["name"].startswith(component + ".") for r in listed), listed
    assert all(re.fullmatch(r"\d+ (s|min)", r["age"]) for r in listed), listed
    members = page.locator("#channels-table tbody tr", has=page.locator("td[data-col=name]", has_text=array.rsplit(".", 1)[1]))
    assert not members.locator(".members").is_visible()
    members.locator("summary").click()
    # The table is drawn again when a value arrives: the array stays open.
    seen = page.evaluate(NEWEST)
    page.wait_for_function(f"() => {NEWEST} > {seen}")
    keys = members.locator(".members .key").all_text_contents()
    assert members.locator(".members").is_visible() and keys[:2] == ["0", "1"], keys


def test_each_column_sorts_by_a_click_on_its_header_and_is_hidden_by_its_box(page):
    shown(page)
    sort_and_hide_columns(page, "channels", "channels-table", ["time", "ground", "id", "name", "value"], live=True)


def test_edit_view_keeps_the_channels_ticked(page, gds):
    """As the Python page: a box per channel, Clear, Save, Load, Done; with a view, only its channels are listed."""
    shown(page)
    other = next(r["body"]["name"] for r in gds.client.latest(CHANNEL) if r["body"]["name"] != COUNTER)
    every = page.locator("#channels-table tbody tr").count()
    page.click("#view-edit")
    assert page.locator("#channels-table tbody .in-view").count() > every  # channels without a value too
    assert [page.locator(f"#{i}").count() for i in ("view-clear", "view-save", "view-load", "view-done")] == [1] * 4
    # One by its box, one by the box of the header.
    page.fill("#channels-filter", COUNTER)
    page.locator("#channels-table tbody .in-view").first.check()
    page.fill("#channels-filter", other)
    page.check("#view-all")
    saved = urllib.parse.unquote(page.get_attribute("#view-save", "href").rsplit(",", 1)[1])
    assert sorted(saved.split("\n")) == sorted([COUNTER, other]), saved
    page.click("#view-done")
    assert sorted(r["name"] for r in rows(page, "#channels-table")) == sorted([COUNTER, other])
    page.click("#view-edit")
    page.click("#view-clear")
    page.click("#view-done")
    assert page.locator("#channels-table tbody tr").count() >= every
