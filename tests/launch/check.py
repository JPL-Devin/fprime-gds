#!/usr/bin/env python3
"""`fgds run --deployment <build artefact directory>` against the Ref that was built:

  1. the dictionary and the application are found in the directory; the application is started once the
     link listens, connects, and its output is in `app.log` of the run directory;
  2. everything the run writes is in its run directory: the database, the logs, and a downlinked file
     (no `--files-directory`);
  3. the status reports the size of the database, the free space and no unstored record;
  4. an interrupt (Ctrl-C) stops the GDS and the application: exit code 0, no process left.

Usage: check.py <fgds binary> <Ref binary> <directory for output>
"""
import json
import os
import shutil
import signal
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "compare"))
import scenario  # noqa: E402

FGDS, REF, OUT = sys.argv[1:4]
shutil.rmtree(OUT, ignore_errors=True)
os.makedirs(OUT)
# <deployment>/bin/Ref
DEPLOYMENT = os.path.dirname(os.path.dirname(os.path.abspath(REF)))
HTTP, LINK = scenario.free_port(), scenario.free_port()
API = f"http://127.0.0.1:{HTTP}/api/v1"


def step(text):
    print(f"  ok: {text}")


def get(path):
    with urllib.request.urlopen(API + path, timeout=10) as response:
        return json.load(response)


def post(path, body):
    request = urllib.request.Request(API + path, json.dumps(body).encode(), {"content-type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def applications():
    """The processes running the Ref of this check on the link of this check."""
    found = []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as file:
                arguments = file.read().split(b"\0")
        except OSError:
            continue
        if arguments[0].decode() == os.path.join(DEPLOYMENT, "bin", "Ref") and str(LINK).encode() in arguments:
            found.append(int(pid))
    return found


with open(f"{OUT}/down-source.bin", "wb") as file:
    file.write(bytes(range(256)) * 8)
gds = scenario.start([FGDS, "run", "--deployment", DEPLOYMENT, "--bind", f"127.0.0.1:{HTTP}", "--logs", "logs",
                      "--comm-tcp-address", f"127.0.0.1:{LINK}"], open(f"{OUT}/fgds.log", "w"), cwd=OUT,
                     # With the default action for SIGINT, whatever this check itself was started with.
                     preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
try:
    scenario.wait_for("fgds", lambda: get("/version"))
    scenario.wait_for("telemetry from the application", lambda: get("/records?kind=fprime.channel&limit=1")["records"])
    (run,) = os.listdir(f"{OUT}/logs")
    run = f"{OUT}/logs/{run}"
    assert len(applications()) == 1, applications()
    assert get("/dictionary")["metadata"]["deploymentName"] == "Ref.Ref"
    assert os.path.getsize(f"{run}/app.log") > 0, "the output of the application is not kept"
    step("the dictionary and the application of the deployment are found; the application runs, its output is in app.log")

    post("/commands", {"name": "FileHandling.fileDownlink.SendFile", "args": ["down-source.bin", "down.bin"]})
    scenario.wait_for("the downlinked file", lambda: os.path.exists(f"{run}/files/downlink/down.bin"), 60)
    with open(f"{run}/files/downlink/down.bin", "rb") as file:
        assert file.read() == bytes(range(256)) * 8
    # The application runs where the GDS was started and keeps its own files there (DpCat).
    assert set(os.listdir(OUT)) == {"down-source.bin", "fgds.log", "logs", "DpCat"}, os.listdir(OUT)
    assert {"app.log", "files", "gds.db", "raw.log"} <= set(os.listdir(run)), os.listdir(run)
    step("the database, the logs and the downlinked file are in the run directory, and nothing is written elsewhere")

    storage = get("/status")["storage"]
    assert storage["state"] == "ok" and storage["unstored"] == 0 and storage["gap"] is None, storage
    assert storage["size_bytes"] >= os.path.getsize(f"{run}/gds.db") > 0 and storage["free_bytes"] > 0, storage
    assert storage["low_space"] is False, storage
    step(f"status: database of {storage['size_bytes']} bytes, {storage['free_bytes'] >> 20} MiB free, no record unstored")

    started = time.monotonic()
    gds.send_signal(signal.SIGINT)
    assert gds.wait(timeout=10) == 0, gds.returncode
    scenario.wait_for("the end of the application", lambda: not applications(), 5)
    step(f"an interrupt stops the GDS and the application in {time.monotonic() - started:.1f} s, exit code 0")
finally:
    scenario.stop(gds)
