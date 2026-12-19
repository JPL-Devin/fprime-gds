#!/usr/bin/env python3
"""The browser UI against a running Ref: what a user sees and does in each tab.

Usage: ui.py <fgds binary> <browser-gds binary> <Ref binary> <dictionary> <directory for logs and screenshots>

The stock binary is what every check runs, except the one of a tab that fails: that tab is in browser-gds.
"""
import base64
import csv
import json
import urllib.parse
import zlib
import os
import re
import shutil
import socket
import struct
import time
import subprocess
import sys
from datetime import datetime
from email.utils import parsedate_to_datetime

from playwright.sync_api import expect, sync_playwright

import subprocess

import harness
from harness import rows, scenario, show, step

BINARY, BROKEN_BINARY, REF, DICTIONARY, OUT = sys.argv[1:6]
os.makedirs(OUT, exist_ok=True)
# In the order of the Python GDS page, then the tab it does not have.
TABS = {"commands": "Commanding", "events": "Events", "channels": "Channels", "uplink": "Uplink", "downlink": "Downlink",
        "dictionary": "Dictionaries", "charts": "Charts", "logs": "Logs", "sequences": "Sequences", "dashboard": "Dashboard",
        "advanced": "Advanced",
        "data-products": "Data Products"}
ELEMENTS = {"commands": "commands-tab", "events": "events-tab", "channels": "channels-tab",
            "dictionary": "dictionary-tab", "logs": "logs-tab", "advanced": "advanced-tab",
            "uplink": "fgds-uplink", "downlink": "fgds-downlink", "data-products": "data-products-tab",
            "charts": "charts-tab", "sequences": "fgds-sequences", "dashboard": "dashboard-tab"}
HTML = '<img src=x onerror=injected=1><b>x</b>'  # within the 40 characters of the argument
NO_OP_STRING = "CdhCore.cmdDisp.CMD_NO_OP_STRING"
COUNTER = "CdhCore.cmdDisp.CommandsDispatched"


def choose(page, name):
    page.select_option("#command-select", name)
    expect(page.locator("#command-name")).to_contain_text(name)


def events_named(page, name):
    return [r for r in rows(page, "#events-table") if r["name"].endswith(name)]


def counter(page):
    found = [r for r in rows(page, "#channels-table") if r["name"] == COUNTER]
    return int(found[0]["value"]) if found else None


def stock(browser, gds):
    problems = []
    page = harness.open_page(browser, gds.url, problems)

    # Each tab loads: its button, its element, and content from the API.
    titles = page.eval_on_selector_all("#tabs button", "all => all.map((b) => [b.dataset.tab, b.textContent])")
    assert list(map(tuple, titles)) == list(TABS.items()), titles
    content = {"commands": "#command-select option", "events": "#events-table tbody tr",
               "channels": "#channels-table tbody tr", "dictionary": "#dictionary-table tbody tr",
               "logs": "#logs-select option", "advanced": "#advanced-plugins tbody tr",
               "uplink": "#files", "downlink": "table", "data-products": "table.products",
               "charts": ".chart-channel option", "sequences": "#sequence-editor .CodeMirror", "dashboard": "#dashboard-open"}
    for tab in TABS:
        show(page, tab)
        page.wait_for_selector(f"{ELEMENTS[tab]} {content[tab]}", state="attached")
        assert page.locator(".error-panel").count() == 0
    expect(page.locator("#link-state")).to_contain_text("connected")
    expect(page.locator("#gds-state")).to_contain_text("running")
    step(f"each tab loads and shows data: {', '.join(TABS.values())}; the header reports the GDS running and the link connected")

    # Events and channels are followed from the moment their tab is first shown.
    show(page, "channels")
    page.wait_for_function("() => document.querySelector('channels-tab').dataset.history === 'loaded'")
    page.wait_for_function(f"""() => [...document.querySelectorAll('#channels-table td[data-col=name]')]
        .some((cell) => cell.textContent === '{COUNTER}')""")
    before = counter(page)

    # A sample received more than a minute ago is marked in its Age cell; a fresh one is not.
    age = page.locator(f"#channels-table tr:has(td[data-col=name]:text-is('{COUNTER}')) td[data-col=age] .stale")
    assert age.count() == 0
    page.evaluate("() => { window.realNow = Date.now; Date.now = () => window.realNow() + 120000; }")
    expect(age).to_have_count(1)
    assert "stale" in age.evaluate("(e) => getComputedStyle(e, '::after').content")
    page.evaluate("() => { Date.now = window.realNow; }")
    expect(age).to_have_count(0)
    step("Channels: a sample older than a minute is marked stale in its Age cell")

    # `channels_display_last_received` of the Advanced tab: ticked at first; cleared, a sample with a later time
    # is still shown. (A sample with an earlier time is not sent by Ref: that part of the rule is not checked here.)
    show(page, "advanced")
    assert page.is_checked("#channels-display-last-received")
    page.uncheck("#channels-display-last-received")
    show(page, "channels")
    newest = "Math.max(...[...document.querySelectorAll('#channels-table tbody tr')].map((row) => Number(row.dataset.row)))"
    seen = page.evaluate(newest)
    page.wait_for_function(f"() => {newest} > {seen}")
    show(page, "advanced")
    page.check("#channels-display-last-received")
    show(page, "channels")
    before = counter(page)
    step("Advanced: the channels_display_last_received box is ticked at first; cleared, a later sample is still shown")

    # A command with no argument, sent from the Commanding tab, produces its events.
    show(page, "commands")
    choose(page, "CdhCore.cmdDisp.CMD_NO_OP")
    page.click("#command-send")
    expect(page.locator("#command-message")).to_contain_text("CMD_NO_OP sent")
    show(page, "events")
    page.wait_for_function("""() => ['NoOpReceived', 'OpCodeCompleted'].every((name) =>
        [...document.querySelectorAll('#events-table td[data-col=name]')].some((cell) => cell.textContent.endsWith(name)))""")
    received = events_named(page, "NoOpReceived")[-1]
    assert received["text"] == "Received a NO-OP command" and received["severity"] == "ACTIVITY_HI", received
    colour = page.eval_on_selector("#events-table tr.sev-ACTIVITY_HI", "(row) => getComputedStyle(row).backgroundColor")
    assert colour == "rgb(128, 177, 211)", colour
    step(f"CMD_NO_OP sent from the Commanding tab; the Events tab shows {received['name']} "
         f"({received['severity']}, {received['text']!r}, {received['time']}) and the completion, in the severity colour")

    # Typed inputs: a wrong value is refused in the page; an enum argument is a list of its constants.
    show(page, "commands")
    choose(page, "CdhCore.cmdDisp.CMD_TEST_CMD_1")
    page.fill("[data-arg=arg1]", "not a number")
    page.fill("[data-arg=arg2]", "2.5")
    page.fill("[data-arg=arg3]", "300")
    flown = lambda: [r for r in gds.get("/records?kind=fprime.command&limit=10000")["records"] if r["body"]["outcome"] != "rejected"]
    sent = len(flown())
    page.click("#command-send")
    expect(page.locator("#command-message.error-text")).to_contain_text("CMD_TEST_CMD_1 was not sent: argument arg1")
    assert len(flown()) == sent, "an invalid command was sent"
    # The GDS checks the values: the page shows its answer, and marks an input left empty.
    cases = [("arg1", "-5", None), ("arg1", "0", None), ("arg1", "", "an argument has no value"),
             ("arg1", "2147483648", "out of range for I32"), ("arg1", "abc", "not an integer"),
             ("arg3", "0b101", None), ("arg3", "0o17", None), ("arg3", "0x10", None), ("arg3", "255", None),
             ("arg3", "256", "out of range for U8"), ("arg3", "-1", "out of range for U8")]
    assert page.get_attribute("[data-arg=arg2]", "type") == "number", "a float is a number input"
    for name, text, message in cases:
        for key, good in (("arg1", "1"), ("arg2", "-2.5"), ("arg3", "1")):
            page.fill(f"[data-arg={key}]", text if key == name else good)
        sent = len(flown())
        page.click("#command-send")
        if message is None:
            expect(page.locator("#command-message")).to_contain_text("CMD_TEST_CMD_1 sent")
            assert len(flown()) == sent + 1, (name, text)
        else:
            expect(page.locator("#command-message.error-text")).to_contain_text(message)
            assert ("invalid" in page.get_attribute(f"[data-arg={name}]", "class")) == (text == ""), (name, text)
            assert len(flown()) == sent, f"{name}={text!r} was sent"
    step(f"command inputs: {len(cases)} integer texts sent, or refused by the GDS with its message under the form; "
         "an input left empty is marked; a negative float is sent")
    # Every form of number the Python GDS page takes, typed key by key; what is compared is the packet sent.
    def last_command():
        return gds.get("/records?kind=fprime.command&limit=10000")["records"][-1]

    def typed(values):
        """Type each text into its input, send, and return the bytes of the arguments (None when refused)."""
        before = last_command()["seq"]
        for key, text in values.items():
            page.fill(f'[data-arg="{key}"]', "")
            page.locator(f'[data-arg="{key}"]').press_sequentially(text)
        shown = {key: page.input_value(f'[data-arg="{key}"]') for key in values}
        page.click("#command-send")
        expect(page.locator("#command-message")).to_be_visible()
        if "error-text" in (page.get_attribute("#command-message", "class") or ""):
            return shown, None
        scenario.wait_for("the command", lambda: last_command()["seq"] != before, 10)
        return shown, base64.b64decode(last_command()["raw"])

    floats = [("1e3", 1000.0), ("1E3", 1000.0), ("-2.5e-3", -0.0025), ("1e-2", 0.01), (".5", 0.5), ("-.5", -0.5),
              ("-0", -0.0), ("3.25", 3.25), ("-17", -17.0), ("1.5e+2", 150.0)]
    for text, value in floats:
        shown, raw = typed({"arg1": "1", "arg2": text, "arg3": "5"})
        assert shown["arg2"] == text, f"{text!r} typed, the field shows {shown['arg2']!r}"
        assert raw is not None and raw.endswith(struct.pack(">ifB", 1, value, 5)), (text, raw and raw.hex())
    integers = [("arg3", "0b101", 5), ("arg3", "0B11", 3), ("arg3", "0o17", 15), ("arg3", "0O7", 7), ("arg3", "0x10", 16),
                ("arg3", "0XfF", 255), ("arg3", "200", 200), ("arg1", "-2147483648", -2147483648), ("arg1", "17", 17)]
    for name, text, value in integers:
        shown, raw = typed({"arg1": "1", "arg2": "2", "arg3": "5", name: text})
        expected = {"arg1": 1, "arg3": 5, name: value}
        assert raw is not None and raw.endswith(struct.pack(">ifB", expected["arg1"], 2.0, expected["arg3"])), \
            (name, text, raw and raw.hex())
    # A text that is not a number, in a float field: the field stays empty and nothing is sent.
    for text in ("abc", "e", "1e", "--1", "-Infinity", "1e400", "NaN", "-inf"):
        # A valid command first: the message of the text before is gone.
        assert typed({"arg1": "1", "arg2": "2", "arg3": "5"})[1] is not None
        shown, raw = typed({"arg1": "1", "arg2": text, "arg3": "5"})
        assert raw is None, f"{text!r} was sent as {raw.hex()}"
    choose(page, "Ref.typeDemo.SEND_SCALARS")
    members = {"i8": "-8", "i16": "-16", "i32": "-32", "i64": "-64", "u8": "0x8", "u16": "0b10000", "u32": "0o40",
               "u64": "64", "f32": "2.5e1", "f64": "-2.5e-3"}
    shown, raw = typed({f"scalar_input.{name}": text for name, text in members.items()})
    assert raw is not None and raw.endswith(struct.pack(">bhiqBHIQfd", -8, -16, -32, -64, 8, 16, 32, 64, 25.0, -0.0025)), \
        raw and raw.hex()
    # A member out of range: its own message, and the sentence the Python page writes under the struct.
    shown, raw = typed({f"scalar_input.{name}": text for name, text in {**members, "u64": "18446744073709551616"}.items()})
    assert raw is None, raw and raw.hex()
    assert "u64" in page.text_content("#command-message"), page.text_content("#command-message")
    shown, raw = typed({"scalar_input.u64": "64", "scalar_input.i8": "200", "scalar_input.f32": "x"})
    assert raw is None, raw and raw.hex()
    step(f"numbers typed key by key: {len(floats)} float texts (exponent, sign, leading dot), {len(integers)} integer "
         "texts (binary, octal, hexadecimal, decimal) and the ten members of SEND_SCALARS are sent with the bytes "
         "of the value; 4 texts that are not numbers are refused")
    # The frames the Python GDS page sent to Ref for the same steps; the command packet is inside.
    untouched = "20440425001000c0000018000005002003000000000000000a6e6f66696c652e62696efff9be"
    kept = "2044041a001000c020000d00001000500300000000000000017513"
    page.reload()
    page.wait_for_selector("body[data-ready=true]")
    show(page, "commands")
    choose(page, "FileHandling.fileManager.RemoveFile")
    assert page.input_value("[data-arg=ignoreErrors]") == "", "a Boolean nobody touched has a value"
    shown, raw = typed({"fileName": "nofile.bin"})
    assert raw is None, "RemoveFile was sent with a Boolean nobody chose"
    page.select_option("[data-arg=ignoreErrors]", "true")
    assert page.input_value("#command-string") == 'FileHandling.fileManager.RemoveFile, "nofile.bin", true'
    shown, raw = typed({"fileName": "nofile.bin"})
    assert raw is not None and raw.hex() in untouched, raw and raw.hex()
    for text, elements in (("Ref.typeDemo.CHOICES, [ONE]", (0, 0)), ("Ref.typeDemo.CHOICES, [ONE, TWO]", (0, 1)),
                           ("Ref.typeDemo.CHOICES, [ONE]", (0, 1))):
        page.fill("#command-string", text)
        page.press("#command-string", "Tab")
        shown, raw = typed({})
        assert raw is not None and raw.endswith(struct.pack(">ii", *elements)), (text, raw and raw.hex())
    assert raw.hex() in kept, raw.hex()
    step("a Boolean nobody touched has no value and nothing is sent; chosen, RemoveFile is sent with its bytes; "
         "`CHOICES, [ONE]` sends [ONE, ONE] on a new form and [ONE, TWO] after [ONE, TWO] was sent, its bytes")
    choose(page, "CdhCore.events.SET_EVENT_FILTER")
    # The tooltip of an argument: its type, then what the dictionary says of it.
    described = {c["name"]: c for c in gds.get("/dictionary")["commands"]}["CdhCore.events.SET_EVENT_FILTER"]["formalParams"][0]
    tip = page.get_attribute("select[data-arg=filterLevel]", "title")
    assert tip == f"{described['type']['name']}: {described['annotation']}", tip
    choose(page, NO_OP_STRING)
    assert page.get_attribute("[data-arg=arg1]", "title").startswith("string (at most 40 bytes): "), page.get_attribute("[data-arg=arg1]", "title")
    choose(page, "CdhCore.events.SET_EVENT_FILTER")
    step(f"Commanding: the tooltip of an argument is its type and its description in the dictionary ({tip!r})")
    options = page.eval_on_selector("select[data-arg=filterLevel]", "(s) => [...s.options].map((o) => o.value)")
    assert "WARNING_HI" in options and "ACTIVITY_LO" in options, options
    page.select_option("select[data-arg=filterLevel]", "ACTIVITY_LO")
    page.select_option("select[data-arg=filterEnabled]", "ENABLED")
    page.click("#command-send")
    expect(page.locator("#command-message")).to_contain_text("SET_EVENT_FILTER sent")
    step(f"CMD_TEST_CMD_1 with a text for an I32 and 300 for a U8 is refused in the page; "
         f"SET_EVENT_FILTER sent with enum inputs ({', '.join(options)})")

    # A text longer than the type holds is refused; an empty text is a value and is sent.
    choose(page, NO_OP_STRING)
    page.fill("[data-arg=arg1]", "x" * 60)
    sent = len(flown())
    page.click("#command-send")
    expect(page.locator("#command-message.error-text")).to_contain_text("exceeds maximum 40")
    assert len(flown()) == sent, "a string of 60 characters was sent"
    page.fill("[data-arg=arg1]", "")
    page.click("#command-send")
    expect(page.locator("#command-message")).to_contain_text("CMD_NO_OP_STRING sent")
    scenario.wait_for("the empty string in the history", lambda: rows(page, "#command-history")[0]["string"] == f'{NO_OP_STRING}, ""', 10)
    assert rows(page, "#command-history")[0]["string"] == f'{NO_OP_STRING}, ""'
    step("CMD_NO_OP_STRING: 60 characters are refused; an empty text is sent")
    # A string that contains HTML is shown as text everywhere it appears.
    choose(page, NO_OP_STRING)
    page.fill("[data-arg=arg1]", HTML)
    page.click("#command-send")
    expect(page.locator("#command-message")).to_contain_text("CMD_NO_OP_STRING sent")
    history = rows(page, "#command-history")
    assert history[0]["string"] == f'{NO_OP_STRING}, "{HTML}"', history[0]
    show(page, "events")
    page.wait_for_function("""() => [...document.querySelectorAll('#events-table td[data-col=name]')]
        .some((cell) => cell.textContent.endsWith('NoOpStringReceived'))""")
    # The event of the empty string sent above may be the last one for a moment.
    scenario.wait_for(
        "the event of the string that contains HTML",
        lambda: events_named(page, "NoOpStringReceived")[-1]["text"] == f"Received a NO-OP string={HTML}",
        10,
    )
    show(page, "logs")
    page.select_option("#logs-select", "fprime.event")
    expect(page.locator("#logs-text")).to_contain_text(HTML)
    injected = page.evaluate("""() => [window.injected === undefined,
        document.querySelectorAll('#tab img, #tab b, #tab script').length]""")
    assert injected == [True, 0], injected
    step(f"the string {HTML!r} is shown as text in the command history, the Events tab and the Logs tab; nothing ran")

    # Load and resend from the command history.
    show(page, "commands")
    page.click("#command-history tbody tr:first-child button[data-action=load]")
    assert page.input_value("[data-arg=arg1]") == HTML
    page.click("#command-history tbody tr:first-child button[data-action=resend]")
    page.wait_for_function(f"() => document.querySelectorAll('#command-history tbody tr').length === {len(history) + 1}")
    step("command history: a row loads into the form and is sent again")

    # A command the GDS refuses (a float beyond F32) has a row with its name and its arguments, as the Python page.
    refused = "CdhCore.cmdDisp.CMD_TEST_CMD_1"
    page.fill("#command-string", f"{refused}, 1, 2.5, 1")
    page.press("#command-string", "Tab")
    page.fill("[data-arg=arg2]", "1e39")
    sent = len(rows(page, "#command-history"))
    page.click("#command-send")
    scenario.wait_for("the refused command in the history", lambda: len(rows(page, "#command-history")) == sent + 1, 10)
    row = rows(page, "#command-history")[0]
    assert row["string"] == f"{refused}, 1, 1e+39, 1" and row["outcome"].startswith("rejected"), row
    step(f"a refused command ({refused} with 1e39 for an F32) has a history row: {row['string']!r}")

    # A Command String that is not a command with its arguments, after a command was loaded and sent: the send
    # button sends nothing (no command record in the GDS, no command counted by Ref), and the page says so.
    # The history row loaded shows in the command list too.
    # (A line that leaves arguments out and names the command shown is sent with what the form holds: refused.py.)
    page.fill("#command-string", "CdhCore.cmdDisp.CMD_TEST_CMD_1, 5, 1.5, 7")
    page.press("#command-string", "Tab")
    assert page.input_value("#command-select") == "CdhCore.cmdDisp.CMD_TEST_CMD_1", page.input_value("#command-select")
    commands = lambda: len(flown())
    dispatched = lambda: next(r["body"]["value"] for r in gds.get("/records/latest?kind=fprime.channel")["records"]
                              if r["body"].get("name") == COUNTER)
    page.click("#command-send")
    expect(page.locator("#command-message")).to_contain_text("CMD_TEST_CMD_1 sent")
    # The counter of Ref comes with its telemetry, some time after the commands: wait until it is still for 5 s.
    held = (commands(), scenario.steady(dispatched, quiet=5.0))
    for text in ("", "   ", 'CdhCore.cmdDisp.CMD_NO_OP_STRING, "unfinished', "CdhCore.cmdDisp.CMD_TEST_CMD_1, 5, , 7",
                 "Nope.cmd.DOES_NOT_EXIST", "CdhCore.cmdDisp.CMD_NO_OP_STRING", "FileHandling.fileManager.RemoveFile, a"):
        choose(page, "CdhCore.cmdDisp.CMD_TEST_CMD_1")
        for key, value in (("arg1", "5"), ("arg2", "1.5"), ("arg3", "7")):
            page.fill(f"[data-arg={key}]", value)
        page.fill("#command-string", text)
        page.press("#command-string", "Tab")
        assert page.locator("#command-send").count() == 1, f"{text!r}: no send button"
        page.click("#command-send")
        page.wait_for_timeout(1500)
        assert commands() == held[0], f"{text!r} then the send button: a command went out"
        assert page.locator("#command-message.error-text, #command-string-error, #command-unknown").count(), f"{text!r}: refused in silence"
    after = (commands(), scenario.steady(dispatched, quiet=5.0))
    assert after == held, f"a command went out: {held} before, {after} after"
    step("Command String empty, of spaces, not of the form, of an unknown name, with an argument that is not one, then the send "
         "button: nothing is sent and the page says why")
    # Finding 54: more arguments than the command takes. Refused as on the command line, with its message;
    # nothing is sent and the line stays as typed (the Python page sends the command without the last one).
    for name, line, takes in (
            ("CdhCore.cmdDisp.CMD_NO_OP", "CdhCore.cmdDisp.CMD_NO_OP, 5", 0),
            ("CdhCore.cmdDisp.CMD_NO_OP_STRING", 'CdhCore.cmdDisp.CMD_NO_OP_STRING, "a", 5', 1),
            ("CdhCore.cmdDisp.CMD_TEST_CMD_1", "CdhCore.cmdDisp.CMD_TEST_CMD_1, 5, 1.5, 7, 8", 3),
            ("Ref.typeDemo.CHOICES", 'Ref.typeDemo.CHOICES, ["ONE", "TWO"], 5', 1),
            ("Ref.typeDemo.CHOICE_PAIR", 'Ref.typeDemo.CHOICE_PAIR, {"firstChoice": "ONE", "secondChoice": "TWO"}, 5', 1)):
        for enter in (True, False):
            choose(page, name)
            page.fill("#command-string", line)
            page.press("#command-string", "Enter" if enter else "Tab")
            expect(page.locator("#command-string-error")).to_have_text(f"{name} takes {takes} arguments, {takes + 1} given")
            assert page.input_value("#command-string") == line
            page.click("#command-send")
            page.wait_for_timeout(1000)
            assert commands() == held[0], f"{line!r} then the send button: a command went out"
            assert page.locator("#command-message.error-text, #command-string-error").count(), f"{line!r}: refused in silence"
    assert (commands(), scenario.steady(dispatched, quiet=5.0)) == held
    step("Command String with one argument more than the command takes (0, 1, 3, an array, a structure), then the send "
         "button: `<name> takes N arguments, N+1 given`, nothing is sent")
    choose(page, "CdhCore.cmdDisp.CMD_NO_OP")
    page.click("#command-history tbody tr:has-text('CMD_TEST_CMD_1') button[data-action=load] >> nth=0")
    assert page.input_value("#command-select") == "CdhCore.cmdDisp.CMD_TEST_CMD_1", "the list does not show the row loaded"
    assert page.eval_on_selector_all("#command-form select[data-arg] option", "(all) => all.length") == 0
    choose(page, "FileHandling.fileManager.RemoveFile")
    options = page.eval_on_selector_all("#command-form select[data-arg] option", "(all) => all.map((o) => o.textContent)")
    assert options == ["True", "False"], options
    step("a history row loaded is the one selected in the command list; a boolean is chosen from True and False")
    # The search of the command list reads the names only, and its text goes when a command is shown (finding 50).
    page.fill("#command-filter", "0x1000000")
    assert page.inner_text("#command-none") == "Sorry, no matching options.", "an opcode is searched"
    box = page.locator("#command-none").bounding_box()
    assert page.is_visible("#command-none") and box["width"] > 50 and box["height"] > 8, f"the text is not on screen: {box}"
    assert page.evaluate("""(b) => document.elementFromPoint(b.x + 5, b.y + b.height / 2).closest('#command-none') !== null""", box), \
        "the text is covered"
    page.screenshot(path=f"{gds.out}/no-matching-options.png")
    assert page.eval_on_selector_all("#command-select option", "(all) => all.length") == 0
    page.fill("#command-filter", "zzz")
    page.click("#command-history tbody tr:has-text('CMD_TEST_CMD_1') button[data-action=load] >> nth=0")
    assert page.input_value("#command-filter") == "", "the search text stays after a history row is loaded"
    assert page.input_value("#command-select") == "CdhCore.cmdDisp.CMD_TEST_CMD_1", "nothing is selected after the load"
    page.fill("#command-filter", "no_op_str")
    assert page.eval_on_selector_all("#command-select option", "(all) => all.map((o) => o.value)") == ["CdhCore.cmdDisp.CMD_NO_OP_STRING"]
    page.fill("#command-filter", "")
    step("command list search: names only (`0x1000000`: `Sorry, no matching options.`); the text is cleared when a history row is loaded")

    # One U8 left empty and one holding 300: the message under each, in one press.
    choose(page, "Ref.typeDemo.CHOICES_WITH_FRIENDS")
    fields = page.locator("#command-form [data-arg]")
    kinds = fields.evaluate_all("(all) => all.map((e) => e.tagName)")
    numbers = [i for i, kind in enumerate(kinds) if kind == "INPUT"]
    assert len(numbers) == 2, kinds
    fields.nth(numbers[1]).fill("300")
    page.click("#command-send")
    expect(page.locator("#command-message.error-text")).to_contain_text("an argument has no value")
    marked = fields.evaluate_all("(all) => all.map((e) => e.classList.contains('invalid'))")
    assert [i for i, mark in enumerate(marked) if mark] == [numbers[0]], marked
    step("CHOICES_WITH_FRIENDS with one U8 empty and the other 300: nothing is sent and the empty input is marked")

    # "Show Parameter Commands": ticked at start; without it the _PRM_SET and _PRM_SAVE commands leave the list,
    # but for the one selected.
    listed = lambda: page.eval_on_selector_all("#command-select option", "(all) => all.map((o) => o.value)")
    parameter = lambda names: [n for n in names if n.endswith("_PRM_SET") or n.endswith("_PRM_SAVE")]
    assert page.is_checked("#show-parameter-commands")
    everything = listed()
    assert len(parameter(everything)) >= 2, everything
    choose(page, parameter(everything)[0])
    page.uncheck("#show-parameter-commands")
    assert listed() == [n for n in everything if n not in parameter(everything)[1:]], listed()
    choose(page, NO_OP_STRING)
    assert parameter(listed()) == [] and len(listed()) == len(everything) - len(parameter(everything))
    page.check("#show-parameter-commands")
    assert listed() == everything
    step(f"Show Parameter Commands: ticked at start; unticked, the {len(parameter(everything))} _PRM_SET and _PRM_SAVE "
         "commands leave the list, but for the one selected")

    # Channel values update without a reload.
    show(page, "channels")
    page.wait_for_function(f"""() => [...document.querySelectorAll('#channels-table tbody tr')].some((row) =>
        row.querySelector('[data-col=name]').textContent === '{COUNTER}'
        && Number(row.querySelector('[data-col=value]').textContent) >= {before + 4})""")
    step(f"Channels tab: {COUNTER} went from {before} to {counter(page)} while the page stayed open")

    # The page shows each event once, and the same events as the record API.
    show(page, "events")
    api = [r["seq"] for r in gds.get("/records?kind=fprime.event&limit=10000")["records"]]
    page.wait_for_function(f"() => document.querySelectorAll('#events-table tbody tr').length === {len(api)}")
    shown = page.eval_on_selector_all("#events-table tbody tr", "all => all.map((row) => row.dataset.row)")
    assert sorted(shown, key=int) == api, "the Events tab repeats or misses a record"
    step(f"Events tab: {len(api)} events, the same as the record API, none repeated or missing")

    # Pause holds the table; resume shows what arrived meanwhile.
    page.click("#events-follow")
    gds.post("/commands", {"name": "CdhCore.cmdDisp.CMD_NO_OP", "args": []})
    scenario.wait_for("the events", lambda: len(gds.get("/records?kind=fprime.event&limit=10000")["records"]) >= len(api) + 2)
    assert page.locator("#events-table tbody tr").count() == len(api)
    page.click("#events-follow")
    page.wait_for_function(f"() => document.querySelectorAll('#events-table tbody tr').length >= {len(api) + 2}")
    page.fill("#events-filter", "NoOpStringReceived")
    assert {r["name"].split(".")[-1] for r in rows(page, "#events-table")} == {"NoOpStringReceived"}
    page.fill("#events-filter", "")
    step("Events tab: pause holds the table, resume shows the events that arrived, the filter narrows it")

    # The severity boxes and the component list keep the events of those severities and of that component.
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
    step("Events tab: a severity box that is cleared hides the events of that severity; the component list keeps one component")

    # Channels: the component list; the age of each value; an array opens into its members.
    show(page, "channels")
    page.select_option("#channels-component", "ComCcsds.comQueue")
    queue = rows(page, "#channels-table")
    assert queue and all(r["name"].startswith("ComCcsds.comQueue.") for r in queue), queue
    assert all(re.fullmatch(r"\d+ (s|min)", r["age"]) for r in queue), queue
    depth = page.locator("#channels-table tbody tr", has=page.locator("td[data-col=name]", has_text="comQueueDepth"))
    assert not depth.locator(".members").is_visible()
    depth.locator("summary").click()
    # The table is drawn again every second: the array stays open.
    page.wait_for_timeout(2500)
    keys = depth.locator(".members .key").all_text_contents()
    assert depth.locator(".members").is_visible() and keys[:2] == ["0", "1"], keys
    page.select_option("#channels-component", "")
    step(f"Channels tab: the component list keeps one component; each value has its age ({queue[0]['age']}); "
         f"an array opens into its {len(keys)} members and stays open while values arrive")

    # As the tables of the Python GDS page: a click on a header sorts by the text of that column, ascending,
    # then descending, then as received; each column has a box that hides it.
    def column(table, key):
        return page.eval_on_selector_all(f"#{table} tbody td[data-col={key}]", "(all) => all.map((c) => c.textContent)")
    ordered = "(texts) => texts.slice().sort((a, b) => a.localeCompare(b, undefined, { numeric: true }))"
    for tab, table, keys in (("events", "events-table", ["time", "ground", "id", "name", "severity", "text"]),
                             ("channels", "channels-table", ["time", "ground", "id", "name", "value"])):
        show(page, tab)
        if tab == "events":
            page.click("#events-follow")
        for key in keys:
            received = column(table, key)
            page.click(f"#{table} th[data-col={key}]")
            up = column(table, key)
            # The Python page sorts the description and the value by what it holds, not by the text shown
            # (a command name is an element, a structure an object): parity.py compares those orders with it.
            held = key in ("text", "value")
            # Channels keep arriving: the texts read after the click are compared with themselves in order.
            assert held or up == page.evaluate(ordered, received if tab == "events" else up), f"{tab} {key}: not ascending"
            page.click(f"#{table} th[data-col={key}]")
            down = column(table, key)
            if tab == "channels":
                up = page.evaluate(ordered, down)
            assert held or down == up[::-1] or len(set(up)) < len(up), f"{tab} {key}: not descending"
            assert tab == "channels" or sorted(column(table, key)) == sorted(up)  # channels keep arriving
            page.click(f"#{table} th[data-col={key}]")
            if tab == "events":
                assert column(table, key) == received, f"{tab} {key}: the order received is not back"
            page.click(f"#{tab}-columns summary")
            page.uncheck(f"#{tab}-{key}")
            assert page.locator(f"#{table} th[data-col={key}]").count() == 0
            assert page.locator(f"#{table} tbody td[data-col={key}]").count() == 0
            page.check(f"#{tab}-{key}")
            page.click(f"#{tab}-columns summary")
            assert page.locator(f"#{table} th[data-col={key}]").is_visible()
        if tab == "events":
            page.click("#events-follow")
    step("Events and Channels tables: each column sorts by a click on its header (ascending, descending, as received) "
         "and is hidden and shown by its box")

    # "Edit View" of the Channels tab, as the Python page: a box per channel, Clear, Save, Load, Done; with a view,
    # only its channels are listed.
    show(page, "channels")
    every = page.locator("#channels-table tbody tr").count()
    page.click("#view-edit")
    assert page.locator("#channels-table tbody .in-view").count() > every  # channels without a value too
    assert [page.locator(f"#{i}").count() for i in ("view-clear", "view-save", "view-load", "view-done")] == [1] * 4
    page.fill("#channels-filter", "CommandsDispatched")
    page.locator("#channels-table tbody .in-view").first.check()
    page.fill("#channels-filter", "rateGroup1Comp.RgCycleSlips")
    page.check("#view-all")
    assert page.get_attribute("#view-save", "href").endswith(
        urllib.parse.quote("CdhCore.cmdDisp.CommandsDispatched\nRef.rateGroup1Comp.RgCycleSlips", safe=""))
    page.click("#view-done")
    assert [r["name"] for r in rows(page, "#channels-table")] == ["CdhCore.cmdDisp.CommandsDispatched", "Ref.rateGroup1Comp.RgCycleSlips"]
    page.click("#view-edit")
    page.click("#view-clear")
    page.click("#view-done")
    assert page.locator("#channels-table tbody tr").count() >= every
    step("Channels tab, Edit View: two channels ticked (one by the box of the header) are the only rows after Done; "
         "Save holds their names; Clear brings every channel back")

    # The top bar: the data-flow indicator is on while events or channels arrive; the new-window button opens the page again.
    expect(page.locator("#data-flow")).to_have_attribute("data-flow", "on", timeout=10000)
    with page.context.expect_page() as opened:
        page.click("#new-window")
    # As the Python GDS page, the address names the tab as its button does, and such an address opens that tab.
    assert opened.value.url == page.url == f"{gds.url}/#Channels", opened.value.url
    opened.value.wait_for_selector("#tabs button[data-tab=channels][aria-selected=true]")
    names = {}
    for button in opened.value.locator("#tabs button[data-tab]").all():
        button.click()
        names[button.get_attribute("data-tab")] = opened.value.url.split("#")[1]
    python = ["Commanding", "Events", "Channels", "Uplink", "Downlink", "Dictionaries", "Charts", "Logs", "Sequences", "Dashboard", "Advanced"]
    assert [name for name in names.values() if name != "Data%20Products"] == python, names
    for tab, name in names.items():
        for fragment in (name, tab):
            opened.value.goto(f"{gds.url}/")
            opened.value.goto(f"{gds.url}/#{fragment}")
            opened.value.wait_for_selector(f"#tabs button[data-tab={tab}][aria-selected=true]")
    opened.value.goto("about:blank")
    opened.value.goto(f"{gds.url}/")
    opened.value.wait_for_selector("#tabs button[data-tab=commands][aria-selected=true]")
    assert opened.value.url == f"{gds.url}/", opened.value.url
    opened.value.close()
    step("top bar: the data-flow indicator is on while Ref sends; the new-window button opens the page in a new window; "
         "the address names each tab as the Python GDS page (#Channels), and opens the tab it names")

    # The counters of the top bar, and "Clear All": as the Python GDS page.
    severities = [r["body"]["severity"] for r in gds.get("/records?kind=fprime.event&limit=10000")["records"]]
    expected = [f"WARNING HI: {severities.count('WARNING_HI')}", f"FATAL: {severities.count('FATAL')}", "GDS Errors: 0"]
    scenario.wait_for("the counters", lambda: page.locator("#counters span").all_text_contents() == expected)
    show(page, "events")
    page.click("#events-clear")
    assert page.locator("#events-table tbody tr").count() == 0
    gds.post("/commands", {"name": "CdhCore.cmdDisp.CMD_NO_OP", "args": []})
    page.wait_for_function("() => document.querySelectorAll('#events-table tbody tr').length >= 2")
    assert len(gds.get("/records?kind=fprime.event&limit=10000")["records"]) >= len(severities) + 2
    show(page, "channels")
    assert page.locator("#channels-table tbody tr").count() > 0
    left = page.evaluate("""async () => {
        document.querySelector('#channels-clear').click();
        await document.querySelector('channels-tab').updateComplete;
        return document.querySelectorAll('#channels-table tbody tr').length; }""")
    assert left == 0, left
    page.wait_for_function(f"""() => [...document.querySelectorAll('#channels-table td[data-col=name]')]
        .some((cell) => cell.textContent === {COUNTER!r})""")
    step(f"top bar: {', '.join(expected)}; Clear All empties the Events and Channels tables of the page, which then show "
         "what arrives; the GDS keeps its records")

    # The page takes nothing from another origin.
    other = []
    late = browser.new_page()
    late.on("request", lambda request: other.append(request.url) if not request.url.startswith(gds.url) else None)
    late.goto(gds.url)
    late.wait_for_selector("body[data-ready=true]")
    for tab in TABS:
        show(late, tab)
    policy = late.request.get(gds.url).headers["content-security-policy"]
    assert not other and "default-src 'self'" in policy, (other, policy)
    late.close()
    step(f"every request of the page goes to the GDS itself; policy: {policy}")

    files_and_products(page, gds)
    charts_and_sequences(page, gds, problems)
    dashboard(page, gds)
    stream_that_ends(browser, gds)

    for tab, title in TABS.items():
        show(page, tab)
        page.wait_for_timeout(300)
        page.screenshot(path=f"{OUT}/{title.lower().replace(' ', '-')}.png")
    assert not problems, problems
    step(f"no script error in the page; screenshots in {OUT}")
    page.close()


def files_and_products(page, gds):
    """The Uplink, Downlink and Data Products tabs, with Ref on the other side."""
    content = bytes(range(256)) * 9 + b"the end"
    with open(f"{gds.out}/up.bin", "wb") as file:
        file.write(content)
    show(page, "uplink")
    uplink = page.locator("fgds-uplink")
    expect(uplink).to_contain_text("link: connected")
    # As the Python GDS page: a chosen file waits as NOT STARTED, nothing is sent before "Begin Uplink".
    # The staged row and the pause button as the Python page: the Destination Folder text of the moment the file
    # was added, `0%`, and `Unpause` as long as the GDS has no file.
    uplink.locator("#directory").fill(" some/dir ")
    uplink.locator("#files").set_input_files(f"{gds.out}/up.bin")
    expect(uplink.locator("tr.staged", has_text="up.bin")).to_contain_text("NOT STARTED")
    assert uplink.locator("th").all_text_contents() == [
        "Start Time", "End Time", "Source", "Destination", "State", "Control", "Progress"]
    staged_cells = [c.strip() for c in uplink.locator("tr.staged td").all_text_contents()]
    assert [" ".join(c.split()) for c in staged_cells] == [
        "", "", "up.bin", "some/dir", "NOT STARTED", "Remove Select Packets", "0%"], staged_cells
    # "Select Packets", as the Python page: a list of packet numbers from 1, with its message for anything else.
    uplink.locator("tr.staged .select-packets").click()
    expect(uplink.locator("#packet-selection h3")).to_have_text("Uplink File Packet List")
    uplink.locator("#packetList").fill("1, 0")
    expect(uplink.locator("#packet-selection .error-text")).to_have_text("Specify packet numbers as comma-separated list")
    assert uplink.locator("#packets-save").is_disabled()
    uplink.locator("#packetList").fill("2, 1")
    uplink.locator("#packets-save").click()
    expect(uplink.locator("tr.staged td").nth(2)).to_have_text("up.bin [2, 1]")
    uplink.locator("tr.staged .select-packets").click()
    uplink.locator("#packetList").fill("")
    uplink.locator("#packets-save").click()
    expect(uplink.locator("tr.staged td").nth(2)).to_have_text("up.bin")
    assert uplink.locator("#unpause").count() == 1 and uplink.locator("#pause").count() == 0
    uplink.locator("#directory").fill("")
    page.wait_for_timeout(1000)
    assert gds.get("/files/uplink")["files"] == [] and not os.path.exists(f"{gds.out}/ref/up.bin")
    uplink.locator("tr.staged").get_by_role("button", name="Remove").click()
    expect(uplink.locator("tr.staged")).to_have_count(0)
    uplink.locator("#files").set_input_files(f"{gds.out}/up.bin")
    expect(uplink.locator("#cancel-packet")).to_be_enabled()
    uplink.get_by_role("button", name="Begin Uplink").click()
    # As the Python page: "Send Cancel Packet" is disabled while a file is being sent.
    expect(uplink.locator("#cancel-packet")).to_be_disabled(timeout=10000)
    expect(uplink.locator("tr", has_text="up.bin")).to_contain_text("finished", timeout=30000)
    expect(uplink.locator("#cancel-packet")).to_be_enabled()
    expect(uplink.locator("tr.staged")).to_have_count(0)
    expect(uplink.locator("tr", has_text="up.bin")).to_contain_text(f"{len(content)} / {len(content)} bytes")
    expect(uplink.locator("#pause")).to_have_count(1)
    received = scenario.wait_for("the file on the Ref side", lambda: os.path.getsize(f"{gds.out}/ref/up.bin") == len(content))
    assert received and open(f"{gds.out}/ref/up.bin", "rb").read() == content
    # Times and destination as the Python GDS page writes them: "Sat, 21 Nov 2026 22:53:23 GMT"; the name alone
    # without a directory, and directory, "/", name with one (`os.path.join` in its uplinker).
    cells = uplink.locator("tr", has_text="up.bin").locator("td").all_text_contents()
    http_date = re.compile(r"^(Mon|Tue|Wed|Thu|Fri|Sat|Sun), \d{2} [A-Z][a-z]{2} \d{4} \d{2}:\d{2}:\d{2} GMT$")
    assert http_date.match(cells[0]) and http_date.match(cells[1]), cells
    assert parsedate_to_datetime(cells[0]) <= parsedate_to_datetime(cells[1]), cells
    assert cells[3] == "up.bin", cells
    # What the Python page shows and Ref receives for each text of its Destination Folder field
    # (`os.path.join` in its uplinker), read from that page and from `Ref`'s FileReceived event.
    os.makedirs(f"{gds.out}/ref/dir", exist_ok=True)
    joined = [(".", "./"), ("dir", "dir/"), ("dir/", "dir/"), ("dir//", "dir//"), ("./dir", "./dir/"), ("", "")]
    for index, (directory, prefix) in enumerate(joined):
        name = f"up{index + 2}.bin"
        shutil.copy(f"{gds.out}/up.bin", f"{gds.out}/{name}")
        uplink.locator("#files").set_input_files(f"{gds.out}/{name}")
        uplink.locator("#directory").fill(directory)
        uplink.get_by_role("button", name="Begin Uplink").click()
        expect(uplink.locator("tr", has_text=name)).to_contain_text("finished", timeout=30000)
        assert uplink.locator("tr", has_text=name).locator("td").all_text_contents()[3] == prefix + name, directory
        scenario.wait_for(f"Ref received {prefix}{name}", lambda: any(
            r["body"]["display_text"] == f"Received file {prefix}{name}"
            for r in gds.get("/records?kind=fprime.event&after_seq=0&limit=10000")["records"]))
    uplink.locator("#directory").fill("")
    # Newest first, as the Python page (its list is the uplinked files reversed).
    order = [row.locator("td").nth(3).text_content() for row in uplink.locator("tr:has(td)").all()]
    assert order == ["up7.bin", "./dir/up6.bin", "dir//up5.bin", "dir/up4.bin", "dir/up3.bin", "./up2.bin", "up.bin"], order
    # The filter field and the sorting headers of the tables of the Python page.
    destinations = lambda: [row.locator("td").nth(3).text_content() for row in uplink.locator("tr:has(td)").all()]
    uplink.locator("#uplink-filter").fill("DIR/")
    assert destinations() == ["./dir/up6.bin", "dir//up5.bin", "dir/up4.bin", "dir/up3.bin"], destinations()
    uplink.locator("#uplink-filter").fill("")
    uplink.locator("th", has_text="Destination").click()
    ascending = page.evaluate("(texts) => texts.sort((a, b) => a.localeCompare(b, undefined, { numeric: true }))", order)
    assert ascending != order and destinations() == ascending, destinations()
    uplink.locator("th", has_text="Destination").click()
    assert destinations() == ascending[::-1], destinations()
    uplink.locator("th", has_text="Destination").click()
    assert destinations() == order, destinations()
    step("Uplink tab: the filter field keeps the rows holding the text; a click on a header sorts ascending, a second descending, a third as listed")
    # N9-1: the name is sent as given. Outside ASCII: a notice; a space: none. Ref cuts the name in its event
    # at 40 bytes, here inside a character: the event is shown with the replacement character.
    spaced, accented = "n9 space.txt", "n9-ab" + "\u00e9" * 30 + ".bin"
    for name in (spaced, accented):
        shutil.copy(f"{gds.out}/up.bin", f"{gds.out}/{name}")
        uplink.locator("#files").set_input_files(f"{gds.out}/{name}")
        uplink.get_by_role("button", name="Begin Uplink").click()
        expect(uplink.locator("tr", has_text=name)).to_contain_text("finished", timeout=30000)
        assert uplink.locator("tr", has_text=name).locator("td").all_text_contents()[3] == name
        expect(uplink.locator(".uplink-notice")).to_have_count(0 if name == spaced else 1)
        assert open(f"{gds.out}/ref/{name}", "rb").read() == content
    expect(uplink.locator(".uplink-notice")).to_contain_text("outside ASCII")
    show(page, "events")
    expect(page.locator("events-tab")).to_contain_text("Received file n9-ab" + "\u00e9" * 17 + "\ufffd")
    show(page, "uplink")
    step("Uplink tab: `n9 space.txt` and a 69-byte name outside ASCII reach Ref under these names; the second gives a notice; "
         "its FileReceived event, cut by Ref inside a character, is shown on the Events tab")
    # A file name that holds HTML is shown as text: staged, in the queue, and in the event of Ref.
    name = "<img src=x onerror=injected=1><b>x.bin"
    shutil.copy(f"{gds.out}/up.bin", f"{gds.out}/{name}")
    uplink.locator("#files").set_input_files(f"{gds.out}/{name}")
    expect(uplink.locator("tr.staged")).to_contain_text(name)
    uplink.get_by_role("button", name="Begin Uplink").click()
    expect(uplink.locator("tr", has_text=name)).to_contain_text("finished", timeout=30000)
    assert uplink.locator("tr", has_text=name).locator("td").all_text_contents()[3] == name
    assert open(f"{gds.out}/ref/{name}", "rb").read() == content
    show(page, "events")
    expect(page.locator("events-tab")).to_contain_text(f"Received file {name}")
    show(page, "uplink")
    injected = page.evaluate("""() => [window.injected === undefined,
        document.querySelectorAll('#tab img, #tab b, #tab script').length]""")
    assert injected == [True, 0], injected
    step(f"Uplink tab: the file name {name!r} is shown as text when staged, in the queue and in the event; nothing ran")
    # F10-4: one selection of `..`, good1.txt, good2.txt. The refused file is named with the reason and leaves
    # the staged rows; the two others reach Ref; a second Begin Uplink posts nothing.
    payload = lambda name: {"name": name, "mimeType": "application/octet-stream", "buffer": content}
    uplink.locator("#files").set_input_files([payload(".."), payload("good1.txt"), payload("good2.txt")])
    expect(uplink.locator("tr.staged")).to_have_count(3)
    posts = []
    page.on("request", lambda request: posts.append(request.url) if "/files/uplink?" in request.url else None)
    uplink.get_by_role("button", name="Begin Uplink").click()
    for name in ("good1.txt", "good2.txt"):
        expect(uplink.locator("tr", has_text=name)).to_contain_text("finished", timeout=30000)
        scenario.wait_for(f"Ref received {name}", lambda: open(f"{gds.out}/ref/{name}", "rb").read() == content)
    expect(uplink.locator("tr.staged")).to_have_count(0)
    expect(uplink.locator(".uplink-refused")).to_have_count(1)
    refusal = uplink.locator(".uplink-refused").text_content()
    assert "REFUSED" in refusal and '".."' in refusal and "not a usable file name" in refusal, refusal
    uplink.get_by_role("button", name="Begin Uplink").click()
    page.wait_for_timeout(500)
    assert len(posts) == 3, posts
    uplink.locator(".uplink-refused button").click()
    expect(uplink.locator(".uplink-refused")).to_have_count(0)
    step(f"Uplink tab: `..`, good1.txt and good2.txt chosen together: the first is refused with its reason ({' '.join(refusal.split())!r}) "
         "and leaves the list, the two others reach Ref; Begin Uplink again posts nothing")
    # G3 on the page: a backslash is part of the file name, not a separator (the Python page writes `ab.bin`).
    uplink.locator("#files").set_input_files([payload("a\\b.bin")])
    expect(uplink.locator("tr.staged")).to_contain_text("a\\b.bin")
    uplink.get_by_role("button", name="Begin Uplink").click()
    expect(uplink.locator("tr", has_text="a\\b.bin")).to_contain_text("finished", timeout=30000)
    scenario.wait_for("Ref received a\\b.bin", lambda: open(f"{gds.out}/ref/a\\b.bin", "rb").read() == content)
    assert not os.path.exists(f"{gds.out}/ref/b.bin") and not os.path.exists(f"{gds.out}/ref/ab.bin")
    step("Uplink tab: `a\\b.bin` is written by Ref under its whole name")
    # Three files in the queue, as the Python GDS: the start time is when the file begins, the end time when its
    # end packet is sent, and the next file begins at once (the three start times of the Python page are equal).
    queued = ["queued1.bin", "queued2.bin", "queued3.bin"]
    for name in queued:
        shutil.copy(f"{gds.out}/up.bin", f"{gds.out}/{name}")
    uplink.locator("#files").set_input_files([f"{gds.out}/{name}" for name in queued])
    uplink.get_by_role("button", name="Begin Uplink").click()
    for name in queued:
        expect(uplink.locator("tr", has_text=name)).to_contain_text("finished", timeout=30000)
    times = [[parsedate_to_datetime(text) for text in uplink.locator("tr", has_text=name).locator("td").all_text_contents()[:2]]
             for name in queued]
    for (_, ended), (started, _) in zip(times, times[1:]):
        assert 0 <= (started - ended).total_seconds() <= 1, times
    for name in queued:
        scenario.wait_for(f"Ref received {name}", lambda: open(f"{gds.out}/ref/{name}", "rb").read() == content)
    uplink.locator("th", has_text="Start Time").click()
    # Rows of the same second keep the order of the list, newest first (a neighbour may share it).
    starts = [parsedate_to_datetime(row.locator("td").nth(0).text_content()) for row in uplink.locator("tr:has(td)").all()]
    assert starts == sorted(starts) and "up.bin" in destinations()[:2] and set(queued) <= set(destinations()[-4:]), destinations()
    uplink.locator("th", has_text="Start Time").click()
    uplink.locator("th", has_text="Start Time").click()
    step(f"Uplink tab: three files of the queue begin one after the other with no wait ({[str(t[0].time()) for t in times]}); "
         "sorted by Start Time the rows are in the order of their times")
    step(f"Uplink tab: up.bin ({len(content)} bytes) chosen in the page, sent at once and finished; Ref wrote the same bytes; "
         f"times as the Python page ({cells[0]}); destination shown and received by Ref as the Python page for the "
         f"directories {[d for d, _ in joined]}")

    # A file and a data product come down: the Downlink tab lists both, the directory of
    # downlinked files is the watched directory of the data products.
    show(page, "downlink")
    downlink = page.locator("fgds-downlink")
    gds.post("/commands", {"name": "FileHandling.fileDownlink.SendFile", "args": ["down-source.bin", "down.bin"]})
    expect(downlink.locator("tr", has_text="down.bin").first).to_contain_text("finished", timeout=30000)
    # One link in the Control column of the row, as the Python page, and one in the table of files.
    expect(downlink.locator("a[download='down.bin']")).to_have_count(2)
    assert downlink.locator("table").first.locator("th").all_text_contents() == [
        "Start Time", "End Time", "Source", "Destination", "State", "Control", "Progress", "Problems"]
    # A part of a file ends as finished with its percentage and no problem counted, as on the Python GDS page.
    gds.post("/commands", {"name": "FileHandling.fileDownlink.SendPartial", "args": ["down-source.bin", "part.bin", 100, 500]})
    expect(downlink.locator("tr", has_text="part.bin").first).to_contain_text("finished", timeout=30000)
    part = downlink.locator("tr", has_text="part.bin").first.locator("td").all_text_contents()
    assert http_date.match(part[0]) and http_date.match(part[1]) and part[4] == "finished" and part[5] == "Download" and part[7] == "", part
    assert re.search(r"\(\d+%\)", part[6]) and "(100%)" not in part[6], part
    sources = lambda: downlink.locator("#downlink-table tr:has(td) td:nth-child(3)").all_text_contents()
    listed = sources()
    downlink.locator("#downlink-filter").fill("part")
    assert sources() and all("part" in text for text in downlink.locator("#downlink-table tr:has(td)").all_text_contents()), sources()
    downlink.locator("#downlink-filter").fill("")
    downlink.locator("#downlink-table th", has_text="Source").click()
    assert sorted(sources()) == sorted(listed) and sources()[0] == min(listed), sources()
    for _ in range(2):
        downlink.locator("#downlink-table th", has_text="Source").click()
    assert sources() == listed, sources()
    step("Downlink tab: the filter field and the sorting headers, as the Uplink tab")
    with page.expect_download() as download:
        downlink.locator("tr", has_text="down.bin").first.locator("td").nth(5).locator("a").click()
    assert open(download.value.path(), "rb").read() == open(f"{gds.out}/ref/down-source.bin", "rb").read()
    step("Downlink tab: down.bin sent by Ref is listed as finished, and the file downloaded from the page is the one Ref sent")

    gds.post("/commands", {"name": "DataProducts.dpCat.BUILD_CATALOG", "args": []})
    page.wait_for_timeout(1000)
    gds.post("/commands", {"name": "Ref.dpDemo.Dp", "args": ["IMMEDIATE", 10, "PROC_TYPE_NONE"]})
    product = scenario.wait_for("a data product on the Ref side",
                                lambda: sorted(f for f in os.listdir(f"{gds.out}/ref/DpCat") if f.endswith(".fdp")))[0]
    page.wait_for_timeout(1000)
    gds.post("/commands", {"name": "DataProducts.dpCat.START_XMIT_CATALOG", "args": ["NO_WAIT", False]})
    expect(downlink.locator("tr", has_text=product).first).to_contain_text("finished", timeout=30000)
    show(page, "data-products")
    products = page.locator("data-products-tab")
    row = products.locator("table.products tbody tr")
    expect(row).to_have_count(1, timeout=30000)
    row.click()
    expect(products.locator(".panel table.tree tr").first).to_be_visible(timeout=30000)
    assert products.locator(".bad").count() == 0, products.locator(".bad").all_text_contents()
    shown = products.locator(".panel").inner_text()
    step(f"Data Products tab: {product} downlinked by Ref appears in the watched directory; its detail opens, "
         f"decoded ({products.locator('.panel table.tree tr').count()} lines, {len(shown)} characters)")
    # The records, one row each; the filter keeps the rows that hold its text.
    records = products.locator("table.records tbody tr")
    assert products.locator("table.records th").all_text_contents() == ["#", "Record", "Id", "Value"]
    count = records.count()
    names = products.locator("table.records tbody td:nth-child(2)").all_text_contents()
    assert count > 1 and len(set(names)) == count, names
    products.locator(".record-filter").fill(names[0])
    expect(records).to_have_count(names.count(names[0]))
    products.locator(".record-filter").fill("")
    expect(records).to_have_count(count)
    # The file as Ref wrote it, and the decoded JSON.
    with page.expect_download() as download:
        products.locator("a.raw").click()
    sent = open(f"{gds.out}/ref/DpCat/{product}", "rb").read()
    # The name is the one of the downlinked file, which holds the directory of the flight side.
    assert download.value.suggested_filename.endswith(product) and open(download.value.path(), "rb").read() == sent
    with page.expect_download() as download:
        products.locator("a.export").click()
    exported = json.load(open(download.value.path()))
    assert download.value.suggested_filename.endswith(product.replace(".fdp", ".json")) and len(exported["Records"]) == count
    step(f"Data Products tab: {count} records in a table of one row each, filtered by record name; Download file gives the "
         f"{len(sent)} bytes Ref wrote, Export JSON the decoded product")


def chart_views(page, charts, canvas):
    """Zoom, pan, Reset Zoom, Lock Scale and collapse of the Python GDS page, each done with the pointer on two charts."""
    def view(index):
        chart = canvas.nth(index)
        low, high, bottom, top = (float(chart.get_attribute(f"data-{name}")) for name in ("from", "to", "low", "high"))
        return {"from": low, "to": high, "width": high - low, "height": top - bottom, "low": bottom, "zoomed": chart.get_attribute("data-zoomed")}

    def settled(what, condition):
        scenario.wait_for(what, condition)
        return view(0), view(1)

    def at(index, across, down):
        box = canvas.nth(index).bounding_box()
        return box["x"] + box["width"] * across, box["y"] + box["height"] * down

    def wheel(index, across, down, notches):
        page.mouse.move(*at(index, across, down))
        page.keyboard.down("Alt")
        for _ in range(abs(notches)):
            page.mouse.wheel(0, -100 if notches > 0 else 100)
        page.keyboard.up("Alt")

    def drag(index, key, start, end):
        page.mouse.move(*at(index, *start))
        page.keyboard.down(key)
        page.mouse.down()
        page.mouse.move(*at(index, *end), steps=6)
        page.mouse.up()
        page.keyboard.up(key)

    near = lambda value, wanted, part=0.03: abs(value - wanted) <= part * abs(wanted)
    canvas.nth(0).scroll_into_view_if_needed()
    first, second = view(0), view(1)
    assert near(first["width"], 60000) and near(second["width"], 60000) and first["zoomed"] == "false", (first, second)
    # The wheel without ALT changes nothing.
    page.mouse.move(*at(0, 0.5, 0.5))
    page.mouse.wheel(0, -100)
    page.mouse.wheel(0, 100)
    assert view(0)["zoomed"] == "false"

    wheel(0, 0.5, 0.5, 3)
    zoomed, other = settled("the chart zoomed in by ALT and the wheel", lambda: near(view(0)["width"], 60000 * 0.9 ** 3))
    assert near(zoomed["height"], first["height"] * 0.9 ** 3) and zoomed["zoomed"] == "true", (first, zoomed)
    assert near(other["width"], 60000) and other["zoomed"] == "false", f"the other chart changed without Lock Scale: {other}"
    wheel(0, 0.5, 0.5, -3)
    out, _ = settled("the chart zoomed out again by ALT and the wheel", lambda: near(view(0)["width"], 60000 * 0.9 ** 3 * 1.1 ** 3))
    assert near(out["height"], first["height"] * 0.9 ** 3 * 1.1 ** 3), (first, out)
    wheel(0, 0.5, 0.97, 2)  # over the time axis
    axis, _ = settled("the time range alone zoomed over the time axis", lambda: near(view(0)["width"], out["width"] * 0.81))
    assert near(axis["height"], out["height"], 0.001), (out, axis)

    charts.locator(".chart-reset").first.click()
    again, _ = settled("the first view after Reset Zoom", lambda: view(0)["zoomed"] == "false" and near(view(0)["width"], 60000))
    assert near(again["height"], first["height"], 0.001) and abs(again["to"] - time.time() * 1000) < 3000, (first, again)

    drag(0, "Shift", (0.4, 0.4), (0.6, 0.6))
    moved, other = settled("the chart panned by SHIFT and a drag", lambda: view(0)["zoomed"] == "true")
    behind = time.time() * 1000 - moved["to"]
    assert near(moved["width"], 60000) and 7000 < behind < 20000, f"a drag over a fifth of the chart moves the time range by {behind} ms"
    assert near(moved["height"], first["height"], 0.001) and moved["low"] > first["low"], (first, moved)
    assert other["zoomed"] == "false", other
    time.sleep(1.5)
    assert near(time.time() * 1000 - view(0)["to"], behind, 0.1), "the panned range no longer scrolls with the clock"
    charts.locator(".chart-reset").first.click()
    settled("the first view after Reset Zoom", lambda: view(0)["zoomed"] == "false")

    drag(0, "Alt", (0.3, 0.3), (0.6, 0.7))
    chosen, _ = settled("the chart zoomed into the selection", lambda: view(0)["zoomed"] == "true")
    assert 0.25 * 60000 < chosen["width"] < 0.45 * 60000 and 0.3 * first["height"] < chosen["height"] < 0.65 * first["height"], (first, chosen)
    assert charts.locator(".chart-selection").count() == 0, "the selection rectangle stayed"
    charts.locator(".chart-reset").first.click()
    settled("the first view after Reset Zoom", lambda: view(0)["zoomed"] == "false")

    lock = charts.locator("#chart-lock")
    assert lock.get_attribute("aria-pressed") == "false"
    lock.click()
    assert lock.get_attribute("aria-pressed") == "true"
    wheel(1, 0.5, 0.5, 4)
    one, two = settled("both charts on the time range zoomed in the second", lambda: near(view(1)["width"], 60000 * 0.9 ** 4) and near(view(0)["width"], 60000 * 0.9 ** 4))
    assert abs(one["from"] - two["from"]) < 500 and abs(one["to"] - two["to"]) < 500, (one, two)
    drag(0, "Shift", (0.4, 0.5), (0.6, 0.5))
    one, two = settled("both charts on the time range panned in the first", lambda: time.time() * 1000 - view(1)["to"] > 4000)
    assert abs(one["from"] - two["from"]) < 500 and abs(one["to"] - two["to"]) < 500, (one, two)
    pause = charts.locator(".chart-pause")
    pause.first.click()
    expect(pause.nth(1)).to_have_text("Resume")
    # A paused chart stays where it is: its view, read a second apart, is the same (a running chart moves
    # by a second). Frames under way when Pause is pressed may still be drawn, so the reading is repeated.
    def stopped():
        before = view(1)["to"]
        time.sleep(1)
        return view(1)["to"] == before

    scenario.wait_for("the other chart stopped by Pause with Lock Scale", stopped)
    pause.nth(1).click()
    expect(pause.first).to_have_text("Pause")
    charts.locator(".chart-reset").nth(1).click()
    settled("the first view of both charts after Reset Zoom with Lock Scale", lambda: view(0)["zoomed"] == "false" and view(1)["zoomed"] == "false")
    lock.click()
    assert lock.get_attribute("aria-pressed") == "false"
    wheel(1, 0.5, 0.5, 1)
    one, two = settled("the second chart alone zoomed after Lock Scale is off", lambda: view(1)["zoomed"] == "true")
    assert one["zoomed"] == "false" and near(one["width"], 60000), one
    charts.locator(".chart-reset").nth(1).click()

    collapse = charts.locator(".chart-collapse")
    expect(charts.locator(".chart-title").first).to_have_text(COUNTER)
    collapse.first.click()
    expect(canvas.first).to_be_hidden()
    expect(charts.locator(".chart-channel").first).to_be_hidden()
    expect(collapse.first).to_have_text("Expand")
    expect(canvas.nth(1)).to_be_visible()
    points = int(canvas.first.get_attribute("data-points"))
    collapse.first.click()
    expect(canvas.first).to_be_visible()
    assert int(canvas.first.get_attribute("data-points")) >= points > 0, "the samples of the collapsed chart are lost"
    scenario.wait_for("the chart drawn again after Expand", lambda: page.evaluate("""() => { const c = document.querySelector("charts-tab canvas");
        const d = c.getContext("2d").getImageData(0, 0, c.width, c.height).data;
        let n = 0; for (let i = 3; i < d.length; i += 4) if (d[i]) n += 1; return n; }""") > 100)


def charts_and_sequences(page, gds, problems):
    """The Charts tab plots a channel as it arrives; the Sequences tab builds a sequence and sends it."""
    show(page, "charts")
    charts = page.locator("charts-tab")
    offered = charts.locator(".chart-channel").first.locator("option").all_text_contents()[1:]
    channels = sorted(gds.get("/dictionary")["telemetryChannels"], key=lambda c: c["id"])
    owner = lambda entry: max((c for c in channels if entry == c["name"] or entry.startswith(c["name"] + ".")),
                              key=lambda c: len(c["name"]))["id"]
    identifiers = [owner(entry) for entry in offered]
    assert len(offered) == 175 and identifiers == sorted(identifiers), (len(offered), offered[:5])
    assert {"ComCcsds.comQueue.comQueueDepth.0", "ComCcsds.comQueue.comQueueDepth.1", COUNTER} <= set(offered), offered
    before = [r for r in gds.records("fprime.channel") if r["body"]["name"] == COUNTER]
    assert before, "the counter has samples before the chart"
    charts.locator(".chart-channel").first.select_option(COUNTER)
    canvas = charts.locator("canvas")
    expect(canvas).to_have_count(1)
    points = lambda: int(canvas.get_attribute("data-points") or 0)
    time.sleep(1)
    assert points() == 0, f"{points()} points before any sample arrived"
    gds.post("/commands", {"name": "CdhCore.cmdDisp.CMD_NO_OP", "args": []})
    scenario.wait_for("a point in the chart", points)
    after = [r for r in gds.records("fprime.channel") if r["body"]["name"] == COUNTER][len(before):]
    assert float(canvas.get_attribute("data-first")) == float(after[0]["body"]["value"]), (canvas.get_attribute("data-first"), after[0])
    start = float(canvas.get_attribute("data-from"))
    assert abs(time.time() * 1000 - 60000 - start) < 5000, start
    drawn = page.evaluate("""() => { const c = document.querySelector("charts-tab canvas");
        const d = c.getContext("2d").getImageData(0, 0, c.width, c.height).data;
        let n = 0; for (let i = 3; i < d.length; i += 4) if (d[i]) n += 1; return n; }""")
    assert drawn > 100, drawn
    depth = lambda: [r for r in gds.records("fprime.channel") if r["body"]["name"] == "ComCcsds.comQueue.comQueueDepth"]
    known = len(depth())
    # The chart box changes size when its bottom right corner is dragged, as the Help text says.
    box = canvas.first.bounding_box()
    page.mouse.move(box["x"] + box["width"] - 3, box["y"] + box["height"] - 3)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] - 103, box["y"] + box["height"] + 77, steps=5)
    page.mouse.up()
    scenario.wait_for("the chart drawn in its new size", lambda: (
        abs(canvas.first.bounding_box()["height"] - box["height"] - 80) < 12
        and abs(canvas.first.bounding_box()["width"] - box["width"] + 100) < 12))
    charts.locator("#chart-add").click()
    charts.locator(".chart-channel").nth(1).select_option("ComCcsds.comQueue.comQueueDepth.1")
    expect(canvas).to_have_count(2)
    scenario.wait_for("a point of the array element", lambda: int(canvas.nth(1).get_attribute("data-points") or 0))
    assert float(canvas.nth(1).get_attribute("data-first")) in [float(r["body"]["value"][1]) for r in depth()[known - 1:]]
    chart_views(page, charts, canvas)
    # Export: the points of the chart as CSV, and the picture as PNG.
    with page.expect_download() as download:
        charts.locator(".chart-export-data").first.click()
    lines = open(download.value.path()).read().splitlines()
    plotted = page.evaluate('() => Chart.getChart(document.querySelector("charts-tab canvas")).data.datasets[0].data')
    assert download.value.suggested_filename == f"{COUNTER}.csv" and lines[0] == "time,value", lines[:2]
    assert len(plotted) >= 1 and [(datetime.fromisoformat(a.replace("Z", "+00:00")).timestamp() * 1000, float(b))
                                  for a, b in (line.split(",") for line in lines[1:])] == [
        (float(int(point["x"])), float(point["y"])) for point in plotted], (lines, plotted)
    with page.expect_download() as download:
        charts.locator(".chart-export-image").first.click()
    assert download.value.suggested_filename == f"{COUNTER}.png"
    assert open(download.value.path(), "rb").read(8) == b"\x89PNG\r\n\x1a\n"
    step(f"Charts export: {len(lines) - 1} points of the chart as CSV (time, value), and the chart as a PNG image")
    charts.locator(".chart-remove").first.click()
    expect(canvas).to_have_count(1)
    assert charts.locator(".chart-channel").first.input_value() == "ComCcsds.comQueue.comQueueDepth.1"
    # Load: one chart per known name of the file, each selection list showing the channel its chart plots.
    listed = ["Ref.rateGroup1Comp.RgCycleSlips", COUNTER, "Not.a.Channel", "Ref.typeDemo.ChoiceCh", "CdhCore.version.FrameworkVersion"]
    with open(f"{gds.out}/charts.txt", "w") as file:
        file.write("\n".join(listed) + "\n")
    charts.locator("#chart-load").set_input_files(f"{gds.out}/charts.txt")
    expect(canvas).to_have_count(3)
    shown = lambda: page.evaluate('() => [...document.querySelectorAll("charts-tab .chart-channel")].map((s) => s.selectedOptions[0].textContent)')
    gds.post("/commands", {"name": "CdhCore.cmdDisp.CMD_NO_OP", "args": []})
    scenario.wait_for("a point in the loaded chart of the counter", lambda: int(canvas.nth(2).get_attribute("data-points") or 0))
    counted = [float(r["body"]["value"]) for r in gds.records("fprime.channel") if r["body"]["name"] == COUNTER]
    assert float(canvas.nth(2).get_attribute("data-first")) in counted, "the loaded chart of the counter plots another channel"
    assert shown() == ["ComCcsds.comQueue.comQueueDepth.1", *listed[:2]], f"selection lists after Load: {shown()}"
    assert charts.locator(".chart-title").all_text_contents() == shown(), "titles and selection lists differ after Load"
    assert page.evaluate('() => [...document.querySelectorAll("charts-tab canvas")].map((c) => Chart.getChart(c).data.datasets[0].label)') == shown()
    expect(charts.locator("#chart-unknown")).to_have_text("Not loaded, no such channel in the dictionary: Not.a.Channel")
    expect(charts.locator("#chart-uncharted")).to_have_text(
        "Not loaded, a channel that is not a number cannot be charted: Ref.typeDemo.ChoiceCh, CdhCore.version.FrameworkVersion")
    for _ in range(2):
        charts.locator(".chart-remove").last.click()
    expect(canvas).to_have_count(1)
    assert shown() == ["ComCcsds.comQueue.comQueueDepth.1"], f"selection list after two charts are removed: {shown()}"
    step("Charts Load: a chart per known channel of the file, its selection list and title naming the channel plotted; "
         "the unknown name gets no chart and is named in a line, an enumeration channel and a text channel in another line")
    step(f"Charts tab: {len(offered)} entries in identifier order, array elements by index; {COUNTER} drawn with the "
         f"vendored Chart.js from the first sample after it was chosen ({len(before)} earlier ones are not drawn), "
         "on an axis that ends at the present; a second chart of an array element; ALT and the wheel zoom (both ranges over "
         "the plot, the time range alone over the time axis), ALT and a dragged selection zoom into it, SHIFT and a drag "
         "pan, Reset Zoom gives the first view back, Lock Scale gives both charts one time range, pause and reset, "
         "Collapse hides the chart and Expand shows it again")

    show(page, "sequences")
    tab = page.locator("fgds-sequences")
    text = "; two commands\nR00:00:00 CdhCore.cmdDisp.CMD_NO_OP\nR00:00:01 CdhCore.cmdDisp.CMD_NO_OP_STRING \"from a sequence\"\n"
    written = lambda: page.evaluate('() => document.querySelector("#sequence-editor .CodeMirror").CodeMirror.getValue()')
    write = lambda value: page.evaluate(
        '(value) => document.querySelector("#sequence-editor .CodeMirror").CodeMirror.setValue(value)', value)
    assert written() == "" and not tab.locator("#sequence-run").is_enabled()
    assert not tab.locator("#sequence-binary").is_enabled()
    staged = gds.get("/files/uplink")["directory"]
    expect(tab.locator("#sequence-name-error")).to_have_text("Supply filename ending with .seq")
    tab.locator("#sequence-uplink").click()
    # As the Python page: the answer to the request takes the place of the message of the field.
    expect(tab.locator("#sequence-name-error")).to_have_text("Supply filename with .seq suffix")
    tab.locator("#sequence-name").fill("page.seq")
    # A directory of the flight side; `Ref` runs in a directory of this check, and a command takes 40 characters.
    tab.locator("#sequence-directory").fill(".")
    write("R00:00:00 Not.a.COMMAND\n")
    tab.locator("#sequence-uplink").click()
    wrong = f"{staged}/page.seq:1: 'Not.a.COMMAND' does not match any command in the command dictionary."
    expect(tab.locator("#sequence-result")).to_have_value(wrong)
    refused = wrong
    # Round 10, F10-2: a wrong number of arguments is refused as by `fgds seqgen` and `command-send`, with the
    # line and the command; nothing is built or uplinked.
    uplinks = len(gds.get("/files/uplink")["files"])
    write("R00:00:00 CdhCore.cmdDisp.CMD_NO_OP\nR00:00:01 CdhCore.cmdDisp.CMD_TEST_CMD_1\n"
          "  R00:00:02 CdhCore.cmdDisp.CMD_NO_OP 1, 2\n")
    # As it is written: every error with its line and column, listed under the editor and marked in it.
    where = lambda: [(r.locator("td").nth(0).inner_text(), r.locator("td").nth(1).inner_text())
                     for r in tab.locator("#sequence-problems tbody tr").all()]
    scenario.wait_for("the errors of the text", lambda: len(where()) == 2)
    assert where() == [("2:1", "CdhCore.cmdDisp.CMD_TEST_CMD_1 takes 3 arguments, 0 given"),
                       ("3:3", "CdhCore.cmdDisp.CMD_NO_OP takes 0 arguments, 2 given")], where()
    expect(tab.locator(".CodeMirror-lint-marker-error")).to_have_count(2)
    assert tab.locator(".CodeMirror-lint-mark-error").count() >= 2
    tab.locator("#sequence-problems td.where").nth(1).click()
    assert page.evaluate('() => { const c = document.querySelector("#sequence-editor .CodeMirror").CodeMirror.getCursor(); '
                         'return [c.line, c.ch]; }') == [2, 2]
    # A text that cannot be read has the one error, at the character.
    write("R00:00:00 CdhCore.cmdDisp.CMD_NO_OP\nR00:00:03 ?\n")
    scenario.wait_for("the syntax error", lambda: where() == [("2:11", "syntax error: unexpected '?'")])
    write("R00:00:00 CdhCore.cmdDisp.CMD_NO_OP\nR00:00:01 CdhCore.cmdDisp.CMD_TEST_CMD_1\n"
          "R00:00:02 CdhCore.cmdDisp.CMD_NO_OP 1, 2\n")
    # Build: the errors of the compiler, nothing to save or to uplink.
    tab.locator("#sequence-build").click()
    expect(tab.locator("#sequence-result")).to_have_value(re.compile("CMD_TEST_CMD_1 takes 3 arguments, 0 given"))
    assert not tab.locator("#sequence-binary").is_enabled()
    tab.locator("#sequence-uplink").click()
    expect(tab.locator("#sequence-result")).to_have_value(
        f"{staged}/page.seq:2: CdhCore.cmdDisp.CMD_TEST_CMD_1 takes 3 arguments, 0 given\n"
        f"{staged}/page.seq:3: CdhCore.cmdDisp.CMD_NO_OP takes 0 arguments, 2 given")
    assert len(gds.get("/files/uplink")["files"]) == uplinks
    # The browser logs the refusal of the route; it is the one error expected in the console.
    assert [p for p in problems if "422" not in p] == [], problems
    problems.clear()
    with page.expect_file_chooser() as chooser:
        tab.locator("#sequence-open").click()
    chooser.value.set_files({"name": "opened.seq", "mimeType": "text/plain", "buffer": text.encode()})
    expect(tab.locator("#sequence-name")).to_have_value("opened.seq")
    assert written() == text
    tab.locator("#sequence-name").fill("page.seq")
    with page.expect_download() as download:
        tab.locator("#sequence-save").click()
    assert download.value.suggested_filename == "page.seq" and open(download.value.path()).read() == text
    expect(tab.locator("#sequence-problems")).to_have_text("No problems found in the sequence.")
    # Build alone: the binary is made and can be saved; nothing is uplinked.
    tab.locator("#sequence-build").click()
    expect(tab.locator("#sequence-result")).to_have_value(re.compile(r"^Sequence is \d+ bytes with timebase ANY\nCRC: \d+ \(0x[0-9A-F]+\)\n$"))
    with page.expect_download() as download:
        tab.locator("#sequence-binary").click()
    saved = open(download.value.path(), "rb").read()
    assert download.value.suggested_filename == "page.bin" and len(gds.get("/files/uplink")["files"]) == uplinks
    assert not tab.locator("#sequence-run").is_enabled()
    tab.locator("#sequence-uplink").click()
    expect(tab.locator("#sequence-result")).to_have_value(re.compile("Please confirm"))
    said = tab.locator("#sequence-result").input_value()
    with open(f"{gds.out}/page.seq", "w") as file:
        file.write(text)
    subprocess.run([BINARY, "seqgen", "--dictionary", DICTIONARY, f"{gds.out}/page.seq", f"{gds.out}/page.tool.bin"],
                   check=True, capture_output=True)
    built = open(f"{gds.out}/page.tool.bin", "rb").read()
    scenario.wait_for("the sequence on the Ref side",
                      lambda: os.path.exists(f"{gds.out}/ref/page.bin") and os.path.getsize(f"{gds.out}/ref/page.bin") == len(built))
    assert open(f"{gds.out}/ref/page.bin", "rb").read() == built and saved == built
    scenario.wait_for("the uplink finished", lambda: [t for t in gds.get("/files/uplink")["files"]
                                                     if t["name"] == "page.bin" and t["state"] == "finished"])
    crc = struct.unpack(">I", built[-4:])[0]
    assert said == (f"Sequence is {len(built) - 15} bytes with timebase ANY\nCRC: {crc} (0x{crc:04X})\n"
                    "Uplinking to ./page.bin. Please confirm uplink EVRs before running.\n"), said
    before = len(gds.records("fprime.event"))
    tab.locator("#sequence-run").click()
    expect(tab.locator("#sequence-result")).to_have_value("Sent CS_RUN for ./page.bin")
    scenario.wait_for("the sequence ran", lambda: [e for e in gds.records("fprime.event")[before:]
                                                   if e["body"]["name"] == "Ref.cmdSeq.CS_SequenceComplete"])
    ran = [e["body"]["name"].rsplit(".", 1)[1] for e in gds.records("fprime.event")[before:]]
    assert "NoOpStringReceived" in ran, ran
    # Completion while writing: the commands that hold the word, then the constants of an enumeration argument.
    write("")
    tab.locator("#sequence-editor .CodeMirror").click()
    page.keyboard.type("R00:00:00 cmdDisp.CMD_NO")
    hints = page.locator(".CodeMirror-hints li")
    expect(hints).to_have_text(["CdhCore.cmdDisp.CMD_NO_OP", NO_OP_STRING])
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    assert written() == f"R00:00:00 {NO_OP_STRING}"
    page.keyboard.type(" ")
    expect(tab.locator("#sequence-signature")).to_contain_text("arg1")
    page.keyboard.type('"x"\nR00:00:01 Ref.typeDemo.CHOICE ')
    page.keyboard.press("Control+Space")
    expect(hints).to_have_text(["ONE", "TWO", "RED", "BLUE"])
    page.keyboard.type("R")
    expect(hints).to_have_text(["RED"])
    page.keyboard.press("Enter")
    assert written() == f'R00:00:00 {NO_OP_STRING} "x"\nR00:00:01 Ref.typeDemo.CHOICE RED'
    expect(tab.locator("#sequence-problems")).to_have_text("No problems found in the sequence.")
    step("Sequences editor: errors listed and marked with line and column as the text is written; Build shows the errors "
         "of the compiler or gives the binary to save, without an uplink; command names complete from the dictionary "
         "and the constants of an enumeration argument from its type")
    step(f"Sequences tab: a sequence with an unknown command is refused ({refused.strip()[:60]!r}), one with a command given too few or too many arguments is refused naming line and command; one opened from a file is saved, built "
         f"({len(built)} bytes, equal to `fgds seqgen`), uplinked with the messages of the Python GDS page, and run with "
         f"the Run button: {', '.join(ran)}")


DASHBOARD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "examples", "ref-dashboard.json")


def dashboard(page, gds):
    """The Dashboard tab shows the widgets of a definition file, live, and keeps the file last loaded."""
    show(page, "dashboard")
    tab = page.locator("dashboard-tab")
    load = lambda name, text: tab.locator("#dashboard-file").set_input_files(
        {"name": name, "mimeType": "application/json", "buffer": text.encode()})
    expect(tab.locator("#dashboard-name")).to_contain_text("No dashboard loaded")
    assert not tab.locator("#dashboard-save").is_enabled()
    for text, said in (("{", "wrong.json was not loaded: the file is not JSON"),
                       ('{"widgets": 3}', 'wrong.json was not loaded: the file must hold an object with a list "widgets"')):
        load("wrong.json", text)
        expect(tab.locator("#dashboard-error")).to_contain_text(said)
        assert tab.locator("#dashboard-widgets").count() == 0

    # The example for Ref, as committed.
    tab.locator("#dashboard-file").set_input_files(DASHBOARD)
    expect(tab.locator("#dashboard-title")).to_have_text("Ref overview")
    expect(tab.locator("#dashboard-name")).to_have_text("ref-dashboard.json")
    assert tab.locator("#dashboard-error").count() == 0 and tab.locator(".widget-problem").count() == 0
    value = lambda name: tab.locator(f"gds-widget-channels tr[data-channel='{name}'] td").nth(2)
    expect(value(COUNTER)).to_have_text(re.compile(r"^\d+$"))
    count = int(value(COUNTER).inner_text())
    tab.locator("gds-widget-command button", has_text="No-op").first.click()
    expect(value(COUNTER)).to_have_text(str(count + 1))
    expect(tab.locator("gds-widget-command", has_text="No-op").first.locator("[role=status]")).to_contain_text("sent")
    events = tab.locator("gds-widget-events").first.locator("tbody tr")
    expect(events.first).to_contain_text("OpCodeCompleted")
    # A command form: one input per argument; a command with its arguments in the file.
    form = tab.locator("gds-widget-command", has=page.locator(f"button[title='{NO_OP_STRING}']"))
    form.locator("input[data-arg=arg1]").fill(HTML)
    form.locator("button").click()
    expect(events.filter(has_text="NoOpStringReceived").first).to_contain_text(HTML)
    assert page.evaluate("() => window.injected") is None and tab.locator("gds-widget-events img").count() == 0
    tab.locator("gds-widget-command button", has_text="1 Hz sine").click()
    expect(events.filter(has_text="SettingsChanged").first).to_contain_text("SINE")
    assert len(events.all()) <= 8
    # Tabs: one list of widgets at a time; the chart of the third tab plots the samples that arrive.
    assert tab.locator("gds-widget-chart canvas").count() == 0
    tab.locator("gds-widget-tabs [role=tab]", has_text="Warnings").click()
    expect(tab.locator("gds-widget-events").first).to_be_hidden()
    expect(tab.locator("gds-widget-events").nth(1)).to_contain_text("Warnings and fatal events")
    tab.locator("gds-widget-tabs [role=tab]", has_text="Charts").click()
    canvas = tab.locator("gds-widget-chart canvas")
    expect(canvas).to_have_count(2)
    expect(tab.locator("gds-widget-chart .widget-title")).to_have_text(["Ref.SG1.Output", "Commands dispatched"])
    gds.post("/commands", {"name": "CdhCore.cmdDisp.CMD_NO_OP", "args": []})
    scenario.wait_for("a point in the chart of the dashboard", lambda: int(canvas.nth(1).get_attribute("data-points") or 0))
    page.screenshot(path=f"{OUT}/dashboard-charts.png")
    step("Dashboard tab: a file that is not a definition is refused with the reason; the Ref example shows its title, "
         "channel values that follow the telemetry, events, a command button, a command form and a command with fixed "
         "arguments that are sent, tabs, and charts that plot; text of the flight side is shown as text")

    # The dashboard last loaded is there again in a new page; Save gives the file back; Close forgets it.
    with page.context.expect_page() as opened:
        page.click("#new-window")
    again = opened.value
    expect(again.locator("#dashboard-title")).to_have_text("Ref overview")
    expect(again.locator(f"gds-widget-channels tr[data-channel='{COUNTER}'] td").nth(2)).to_have_text(re.compile(r"^\d+$"))
    with again.expect_download() as download:
        again.locator("#dashboard-save").click()
    assert download.value.suggested_filename == "ref-dashboard.json"
    assert open(download.value.path()).read() == open(DASHBOARD).read()
    again.close()

    # What a definition cannot do: markup is text, a type no plugin provides and a name the dictionary does not have
    # get a box that says so, and the widgets beside them work.
    load("odd.json", json.dumps({"title": HTML, "widgets": [
        {"type": "text", "text": HTML}, {"type": "box", "title": HTML, "widgets": [{"type": "link-state"}, {"type": "script"}]},
        {"type": "command", "command": "Not.a.COMMAND"}, {"type": "chart", "channel": "Ref.typeDemo.ChoiceCh"},
        {"type": "channels", "channels": ["Not.a.Channel", COUNTER]}, "text", {"widgets": []}]}))
    expect(tab.locator("#dashboard-title")).to_have_text(HTML)
    expect(tab.locator("gds-widget-text")).to_have_text(HTML)
    assert tab.locator("#dashboard-widgets img, #dashboard-widgets b, #dashboard-title img").count() == 0
    assert page.evaluate("() => window.injected") is None
    expect(tab.locator(".widget-problem")).to_have_text([
        'Unknown widget type "link-state": no plugin of this GDS provides it.',
        'Unknown widget type "script": no plugin of this GDS provides it.',
        'No such command in the dictionary: "Not.a.COMMAND"',
        'No such numeric channel in the dictionary: "Ref.typeDemo.ChoiceCh"',
        'A widget needs a "type": "text"', 'A widget needs a "type": {"widgets":[]}'])
    expect(value("Not.a.Channel")).to_have_text("no such channel in the dictionary")
    expect(value(COUNTER)).to_have_text(re.compile(r"^\d+$"))
    tab.locator("#dashboard-close").click()
    expect(tab.locator("#dashboard-name")).to_contain_text("No dashboard loaded")
    assert tab.locator("#dashboard-widgets").count() == 0
    page.reload()
    page.wait_for_selector("body[data-ready=true]")
    show(page, "dashboard")
    expect(page.locator("#dashboard-name")).to_contain_text("No dashboard loaded")
    tab.locator("#dashboard-file").set_input_files(DASHBOARD)
    expect(tab.locator("#dashboard-title")).to_have_text("Ref overview")
    step("Dashboard tab: the dashboard last loaded is shown again in a new page and saved as the file loaded; markup in a "
         "definition is shown as text; an unknown widget type, command or channel gets a box naming it; Close forgets "
         "the dashboard")


def stream_that_ends(browser, gds):
    """A subscription whose server ends it continues after the last record delivered (UI-3)."""
    page = browser.new_page()
    # The stream of kind `test.stream` is played by the page itself: the first socket delivers a
    # record, says records were dropped and closes; the second delivers the next record.
    page.add_init_script("""
        window.opened = [];
        const Real = window.WebSocket;
        window.WebSocket = function (url) {
            if (!url.includes("kind=test.stream")) return new Real(url);
            const socket = { close() { setTimeout(() => socket.onclose && socket.onclose({}), 0); } };
            const say = (data) => socket.onmessage && socket.onmessage({ data: JSON.stringify(data) });
            const nth = window.opened.push(url.split("?")[1]);
            setTimeout(() => {
                if (nth === 1) {
                    say({ type: "record", record: { seq: "5" } });
                    say({ type: "lagged", last_seq: "5" });
                    socket.close();
                } else if (nth === 2) say({ type: "record", record: { seq: "6" } });
            }, 0);
            return socket;
        };
    """)
    page.goto(gds.url)
    page.wait_for_selector("body[data-ready=true]")
    page.evaluate("""() => { window.seen = [];
        window.end = gds.records.subscribe({ kinds: ["test.stream"], afterSeq: "3" }, (r) => window.seen.push(r.seq)); }""")
    page.wait_for_function("() => window.seen.length === 2", timeout=10000)
    opened = page.evaluate("window.opened")
    assert page.evaluate("window.seen") == ["5", "6"], page.evaluate("window.seen")
    assert opened == ["kind=test.stream&after_seq=3", "kind=test.stream&after_seq=5"], opened
    page.evaluate("() => window.end()")
    page.wait_for_timeout(1500)
    assert len(page.evaluate("window.opened")) == 2  # ended by the tab: no reconnection
    step("a stream the server ends is opened again after the last record delivered, "
         "not when the tab ended it")
    page.close()


def broken(browser, gds):
    problems = []
    page = harness.open_page(browser, gds.url, problems)
    show(page, "broken")
    panel = page.locator(".error-panel:visible")
    expect(panel).to_contain_text("Broken")
    expect(panel.locator(".plugin")).to_have_text("broken")
    expect(panel).to_contain_text("fails on purpose")
    page.screenshot(path=f"{OUT}/broken.png")
    for tab in TABS:
        show(page, tab)
        expect(page.locator(ELEMENTS[tab])).to_be_visible()
    # A widget type of a project plugin: the dashboard shows it with the options of the definition.
    show(page, "dashboard")
    page.locator("#dashboard-file").set_input_files({"name": "project.json", "mimeType": "application/json", "buffer": json.dumps(
        {"widgets": [{"type": "link-state", "label": "Radio"}]}).encode()})
    expect(page.locator("gds-widget-link-state")).to_have_text("Radio: connected")
    assert page.locator(".widget-problem").count() == 0
    step("a plugin of the project adds the widget type link-state: a dashboard that names it shows it, live")
    show(page, "events")
    count = page.locator("#events-table tbody tr").count()
    gds.post("/commands", {"name": "CdhCore.cmdDisp.CMD_NO_OP", "args": []})
    page.wait_for_function(f"() => document.querySelectorAll('#events-table tbody tr').length >= {count + 2}")
    step("a tab that fails shows an error panel naming its plugin; the other tabs load and the Events tab stays live")
    page.close()


def frame(payload):
    """A packet in the F Prime framing."""
    head = b"\xde\xad\xbe\xef" + struct.pack(">I", len(payload))
    return head + payload + struct.pack(">I", zlib.crc32(head + payload))


def event(identifier, seconds):
    """The packet of an event without arguments."""
    return frame(struct.pack(">HIHBII", 2, identifier, 0, 0, seconds, 0))


PROBLEMS = bytes(range(1, 200)) + frame(struct.pack(">HI", 2, 0x7FFFFFFF) + bytes(11)) + frame(struct.pack(">H", 99) + b"abc")
MANY = 120000
flight = lambda seconds: f"{seconds}.000000"  # as the page writes a time without a base


def tables(browser):
    """The shared table with 120,000 events, the header, the theme, a stored run and the problems of the Advanced tab.

    No Ref: the test is the flight side of the link, so that it sends what it needs.
    """
    out = f"{OUT}/tables"
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)
    no_op = next(e for e in json.load(open(DICTIONARY))["events"] if e["name"] == "CdhCore.cmdDisp.NoOpReceived")
    start = lambda: harness.Gds(BINARY, DICTIONARY, out, framing="fprime", extra=["--database", f"{out}/runs.db"])

    # Run 1: three events and three problems, then the GDS stops.
    gds = start()
    with socket.create_connection(("127.0.0.1", gds.link_port)) as link:
        link.sendall(b"".join(event(no_op["id"], n) for n in range(3)) + PROBLEMS)
        scenario.wait_for("run 1", lambda: len(gds.get("/records?kind=fprime.event")["records"]) == 3)
    gds.stop()

    # Run 2, the live one.
    gds = start()
    link = socket.create_connection(("127.0.0.1", gds.link_port))
    try:
        link.sendall(b"".join(event(no_op["id"], n) for n in range(MANY)))
        scenario.wait_for("the events", lambda: gds.get("/status")["counters"].get("kind.fprime.event") == MANY, 120)
        problems = []
        page = harness.open_page(browser, gds.url, problems)

        # The header: the GDS and the link; the theme, kept by the browser.
        expect(page.locator("#gds-state .badge")).to_have_text("running")
        expect(page.locator("#link-state .badge")).to_have_text("connected")
        background = "() => getComputedStyle(document.body).backgroundColor"
        assert page.evaluate(background) == "rgb(255, 255, 255)"
        page.click("#theme")
        assert page.evaluate(background) == "rgb(22, 25, 29)"
        page.reload()
        page.wait_for_selector("body[data-ready=true]")
        assert page.evaluate(background) == "rgb(22, 25, 29)" and page.get_attribute("html", "data-theme") == "dark"
        show(page, "events")
        page.wait_for_function("() => document.querySelector('events-tab').dataset.history === 'loaded'", timeout=120000)
        page.screenshot(path=f"{OUT}/events-dark.png")
        page.click("#theme")
        assert page.evaluate(background) == "rgb(255, 255, 255)"
        step("header: GDS running, link connected; the dark theme is still there after the page is loaded again")

        # 120,000 events: only a page of them is in the document, and every action answers at once.
        def timed(action, position):
            began = time.monotonic()
            action()
            expect(page.locator("#events-position")).to_have_text(position)
            return time.monotonic() - began
        position = lambda: page.locator("#events-position").text_content()
        times = lambda: [r["time"] for r in rows(page, "#events-table")]
        assert position() == f"{MANY - 199}–{MANY} of {MANY}", position()
        assert page.locator("#events-table tbody tr").count() == 200
        assert page.get_attribute("#events-follow", "aria-pressed") == "true"
        slowest = max(
            timed(lambda: page.click("#events-first"), f"1–200 of {MANY}"),
            timed(lambda: page.click("#events-next"), f"201–400 of {MANY}"),
            timed(lambda: page.click("#events-previous"), f"1–200 of {MANY}"),
            timed(lambda: page.click("#events-last"), f"{MANY - 199}–{MANY} of {MANY}"),
            timed(lambda: page.select_option("#events-rows", "50"), f"{MANY - 199}–{MANY - 150} of {MANY}"),
            timed(lambda: page.click("#events-last"), f"{MANY - 49}–{MANY} of {MANY}"),
            timed(lambda: page.fill("#events-filter", f"{flight(MANY - 2)} -or- {flight(MANY - 1)}"), "1–2 of 2"),
            timed(lambda: page.fill("#events-filter", ""), f"{MANY - 49}–{MANY} of {MANY}"),
        )
        assert page.get_attribute("#events-follow", "aria-pressed") == "false"  # a page was asked for: the table is held
        page.click("#events-table th[data-col=time]")
        page.click("#events-table th[data-col=time]")
        expect(page.locator("#events-table tbody tr:first-child td[data-col=time]")).to_contain_text(flight(MANY - 1))
        page.click("#events-table th[data-col=time]")
        assert slowest < 2, slowest
        # Held, the table does not move when events arrive; it says how many wait. Following again shows them.
        link.sendall(event(no_op["id"], MANY) + event(no_op["id"], MANY + 1))
        expect(page.locator("#events-follow")).to_have_text("Follow latest (2 new)")
        assert position() == f"1–50 of {MANY}", position()  # sorted, the table went to its top and stays there
        page.click("#events-follow")
        expect(page.locator("#events-position")).to_have_text(f"{MANY - 47}–{MANY + 2} of {MANY + 2}")
        assert times()[-1] == flight(MANY + 1), times()[-1]
        step(f"Events tab with {MANY} events: 200 rows in the document; first, next, previous, last, the page size and the "
             f"filter each answer in under 2 s (slowest {slowest:.2f} s); the table sorts; held, it counts what arrives")

        # Export CSV: the rows the filters keep, in the columns shown.
        page.fill("#events-filter", f"{flight(MANY - 2)} -or- {flight(MANY - 1)}")
        page.click("#events-columns summary")
        page.uncheck("#events-ground")
        page.click("#events-columns summary")
        with page.expect_download() as download:
            page.click("#events-export")
        assert download.value.suggested_filename == "events.csv"
        with open(download.value.path(), newline="") as file:
            exported = list(csv.reader(file))
        assert exported[0] == ["Event Time", "Event Id", "Event Name", "Event Severity", "Event Description"], exported[0]
        assert len(exported) == 3 and exported[1][2:] == ["CdhCore.cmdDisp.NoOpReceived", "ACTIVITY_HI", "Received a NO-OP command"]
        page.click("#events-columns summary")
        page.check("#events-ground")
        page.click("#events-columns summary")
        page.fill("#events-filter", "")
        step("Events tab, Export CSV: a header and the 2 rows the filter keeps, without the column that is hidden")

        # The other tables are the same table.
        show(page, "dictionary")
        page.fill("#dictionary-filter", "CMD_NO_OP")
        listed = [r["name"] for r in rows(page, "#dictionary-table")]
        assert listed == ["CdhCore.cmdDisp.CMD_NO_OP", "CdhCore.cmdDisp.CMD_NO_OP_STRING"], listed
        page.click("#dictionary-table th[data-col=name]")
        page.click("#dictionary-table th[data-col=name]")
        assert [r["name"] for r in rows(page, "#dictionary-table")] == listed[::-1]
        # A column title takes the focus and sorts with Enter; the order is said to assistive technology.
        name = page.locator("#dictionary-table th[data-col=name]")
        expect(name).to_have_attribute("aria-sort", "descending")
        name.focus()
        page.keyboard.press("Enter")
        expect(name).to_have_attribute("aria-sort", "none")
        page.keyboard.press("Enter")
        expect(name).to_have_attribute("aria-sort", "ascending")
        assert [r["name"] for r in rows(page, "#dictionary-table")] == listed
        # Every control of the tab has a name: a label, a title, or its text.
        unnamed = page.evaluate("""() => [...document.querySelectorAll('main input:not([hidden]), main select, main textarea, main button')]
            .filter((e) => !(e.labels && e.labels.length) && !e.getAttribute('aria-label') && !e.title && !e.textContent.trim())
            .map((e) => e.outerHTML)""")
        assert unnamed == [], unnamed
        with page.expect_download() as download:
            page.click("#dictionary-export")
        assert open(download.value.path(), newline="").read().count("\r\n") == 3
        page.fill("#dictionary-filter", "")
        show(page, "logs")
        page.select_option("#logs-select", "fprime.event")
        # The page keeps the last 20,000 lines of a log.
        expect(page.locator("#logs-position")).to_have_text("19801–20000 of 20000", timeout=60000)
        page.wait_for_function("() => document.querySelector('logs-tab').dataset.loaded === 'fprime.event'", timeout=60000)
        assert page.get_attribute("#logs-follow", "aria-pressed") == "true"
        page.fill("#logs-filter", flight(MANY - 1))
        expect(page.locator("#logs-text tbody tr")).to_have_count(1)
        page.fill("#logs-filter", "")
        for table in ("command-history", "uplink-table", "downlink-table"):
            show(page, {"command-history": "commands", "uplink-table": "uplink", "downlink-table": "downlink"}[table])
            name = page.get_attribute(f"#{table}", "name")
            assert [page.locator(f"gds-table#{table} #{name}-{part}").count() for part in ("filter", "columns", "position", "export")] == [1] * 4
        step("Dictionaries, Logs, Commanding history, Uplink and Downlink are the same table: filter, sort, pages, columns, export")

        # Advanced: what was received of each kind, and the problems, which Clear hides for good.
        show(page, "advanced")
        link.sendall(PROBLEMS)
        expect(page.locator("#advanced-problems tbody tr")).to_have_count(3)
        found = rows(page, "#advanced-problems")
        assert [(r["kind"], r["problem"], r["packet"], r["bytes"]) for r in found] == [
            ("raw.discarded", "no start word", "", "199"),
            ("gds.decode_error", "event 2147483647 is not in the dictionary", "2", "17"),
            ("gds.unknown_packet", "no decoder matches", "99", "5")], found
        page.wait_for_function(f"""() => [...document.querySelectorAll('#advanced-kinds tbody tr')].some((row) =>
            row.querySelector('[data-col=kind]').textContent === 'fprime.event'
            && row.querySelector('[data-col=received]').textContent === '{MANY + 2}')""")
        # The counts come with the status, which the page reads every second.
        page.wait_for_function("""() => [...document.querySelectorAll('#advanced-kinds tbody tr')].some((row) =>
            row.querySelector('[data-col=kind]').textContent === 'gds.unknown_packet'
            && row.querySelector('[data-col=received]').textContent === '1')""")
        received = {r["kind"]: r["received"] for r in rows(page, "#advanced-kinds")}
        assert (received["gds.decode_error"], received["gds.unknown_packet"], received["raw.discarded"]) == ("1", "1", "1"), received
        assert page.locator("#advanced-link [data-field=storage]").text_content() == "ok"
        page.click("#problems-clear")
        expect(page.locator("#advanced-problems tbody tr")).to_have_count(0)
        page.reload()
        page.wait_for_selector("body[data-ready=true]")
        show(page, "advanced")
        page.wait_for_selector("#advanced-kinds tbody tr")
        expect(page.locator("#advanced-problems tbody tr")).to_have_count(0)
        link.sendall(frame(struct.pack(">H", 98)))
        expect(page.locator("#advanced-problems tbody tr")).to_have_count(1)
        assert len(gds.get("/records?kind=gds.unknown_packet")["records"]) == 2  # the GDS keeps its records
        page.screenshot(path=f"{OUT}/advanced-problems.png")
        step("Advanced: the received count of each record kind; a discarded read, a decode error and an unknown packet are "
             "listed; Clear hides them, also after the page is loaded again; the next problem is shown")

        # A stored run: its records and its dictionary, read only.
        assert page.locator("#run-select option").all_text_contents()[0].strip() == "Run 2 (live)"
        assert not page.locator("#stored-run").is_visible()
        page.select_option("#run-select", "1")
        page.wait_for_selector("body[data-ready=true]")
        assert page.url == f"{gds.url}/?run=1#Advanced", page.url
        expect(page.locator("#stored-run")).to_be_visible()
        expect(page.locator("#advanced-problems tbody tr")).to_have_count(3)
        assert page.is_disabled("#link-disable")
        show(page, "events")
        expect(page.locator("#events-table tbody tr")).to_have_count(3)
        link.sendall(event(no_op["id"], 7))
        show(page, "commands")
        assert page.is_disabled("#command-send")
        show(page, "events")
        assert page.locator("#events-table tbody tr").count() == 3  # nothing of the live run
        # The tabs that work on the live GDS only say so instead of showing it.
        for tab in ("uplink", "downlink", "charts", "logs", "sequences"):
            show(page, tab)
            expect(page.locator(f"[data-unavailable={tab}]")).to_contain_text("Not available while a stored run is shown")
            assert page.locator(ELEMENTS[tab]).count() == 0
        show(page, "events")
        page.screenshot(path=f"{OUT}/stored-run.png")
        page.select_option("#run-select", "2")
        page.wait_for_selector("body[data-ready=true]")
        assert page.url == f"{gds.url}/#Events" and not page.locator("#stored-run").is_visible()
        show(page, "commands")
        assert page.is_enabled("#command-send")
        late = browser.new_page()
        late.goto(f"{gds.url}/?run=9")
        expect(late.locator(".error-panel")).to_contain_text("the database holds no run 9")
        late.close()
        step("run selector: run 1 shows its 3 events and its 3 problems, read only, and nothing of the live run; "
             "run 2 (live) sends again; a run the database does not hold is named")

        # The link goes down: the header says so.
        link.close()
        expect(page.locator("#link-state .badge")).to_have_text("disconnected", timeout=10000)
        expect(page.locator("#link-state .badge")).to_have_class("badge bad")
        assert not problems, problems
        step(f"header: the link is shown {page.locator('#link-state .badge').text_content()} once the flight side is gone")
        page.close()
    finally:
        link.close()
        gds.stop()


def run(binary, check):
    out = f"{OUT}/{check.__name__}"
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(f"{out}/ref/DpCat")  # where Ref runs: its files and its data products
    with open(f"{out}/ref/down-source.bin", "wb") as file:
        file.write(bytes(range(256)) * 20)
    gds = harness.Gds(binary, DICTIONARY, out, extra=[
        "--files-directory", f"{out}/files", "--data-products-dir", f"{out}/files/downlink"])
    gds.out = out
    ref = None
    try:
        ref = scenario.start([REF, "-a", "127.0.0.1", "-p", str(gds.link_port)], open(f"{out}/ref.log", "w"), cwd=f"{out}/ref")
        scenario.wait_for("telemetry from Ref", lambda: gds.get("/records?kind=fprime.channel&limit=1")["records"])
        check(browser, gds)
    finally:
        for process in (ref, gds.process):
            if process:
                scenario.stop(process)


with sync_playwright() as playwright:
    browser = playwright.chromium.launch()
    run(BINARY, stock)
    run(BROKEN_BINARY, broken)
    tables(browser)
    browser.close()
print("browser ui: all checks passed")
