"""Tests of CFDP class 1 uplink and downlink: the uplinker's PDUs are looped back into the downlinker"""

import random
import time

import pytest
from spacepackets.cfdp.pdu import FileDataPdu, PduFactory
from spacepackets.cfdp.pdu.file_data import FileDataParams

from fprime_gds.common.files.cfdp import CfdpDownlinker, CfdpUplinker, modular_checksum
from fprime_gds.common.files.helpers import CFDPChecksum


class Loopback:
    """Stands in for the file encoder: collects the PDUs and optionally hands them to a downlinker"""

    def __init__(self, downlinker=None):
        self.downlinker = downlinker
        self.pdus = []

    def data_callback(self, data):
        self.pdus.append(data)
        if self.downlinker is not None:
            self.downlinker.data_callback(data)


def uplink(uplinker, path, destination):
    """Uplink a file and wait for it to finish"""
    uplinker.enqueue(str(path), destination)
    for _ in range(500):
        if path.exists():
            time.sleep(0.01)
    assert not path.exists(), "Uplink did not finish"
    return uplinker.current_files()[-1]


@pytest.fixture
def downlinker(tmp_path):
    (tmp_path / "down").mkdir()
    downlinker = CfdpDownlinker(str(tmp_path / "down"))
    yield downlinker
    downlinker.timer.stop()


@pytest.fixture
def uplinker(downlinker):
    uplinker = CfdpUplinker(Loopback(downlinker), 1, 42, chunk=100, cooldown=0.0001)
    yield uplinker
    uplinker.exit()


@pytest.mark.parametrize("size", [0, 1, 99, 100, 101, 12345])
def test_round_trip(tmp_path, uplinker, downlinker, size):
    """Files of any size, including empty and chunk-boundary ones, arrive intact"""
    content = random.randbytes(size)
    source = tmp_path / "source.bin"
    source.write_bytes(content)
    assert uplink(uplinker, source, "/some/dir/dest.bin")["state"] == "FINISHED"
    assert (tmp_path / "down" / "_some_dir_dest.bin").read_bytes() == content
    downlinked = downlinker.current_files()[-1]
    assert (downlinked["state"], downlinked["size"]) == ("FINISHED", size)
    assert not downlinker.transactions
    # Metadata, file data in chunks of 100, EOF; all addressed from entity 1 to entity 42
    pdus = [PduFactory.from_raw(pdu) for pdu in uplinker.file_encoder.pdus]
    assert len(pdus) == 2 + (size + 99) // 100
    assert {(pdu.source_entity_id.value, pdu.dest_entity_id.value) for pdu in pdus} == {(1, 42)}


def test_transaction_sequence_numbers_increase(tmp_path, uplinker):
    for expected in range(3):
        source = tmp_path / "source.bin"
        source.write_bytes(b"data")
        uplink(uplinker, source, "dest.bin")
        assert PduFactory.from_raw(uplinker.file_encoder.pdus[-1]).transaction_seq_num.value == expected


def test_modular_checksum(tmp_path):
    """The whole-file checksum matches the incremental one used by the F Prime protocol"""
    content = random.randbytes(70001)
    (tmp_path / "file.bin").write_bytes(content)
    expected = CFDPChecksum()
    expected.update(content, 0)
    assert modular_checksum(tmp_path / "file.bin") == expected.value


def capture(tmp_path, content=b"0123456789" * 50, destination="dest.bin"):
    """PDUs of an uplink of the given content: metadata, 5 file data, EOF"""
    uplinker = CfdpUplinker(Loopback(), 1, 42, chunk=100, cooldown=0.0001)
    source = tmp_path / "source.bin"
    source.write_bytes(content)
    uplink(uplinker, source, destination)
    uplinker.exit()
    return uplinker.file_encoder.pdus


def state(downlinker):
    return downlinker.current_files()[-1]["state"]


def test_out_of_order_and_duplicate_data(tmp_path, downlinker):
    metadata, *data, eof = capture(tmp_path)
    for pdu in [metadata, *reversed(data), data[2], eof]:
        downlinker.data_callback(pdu)
    assert state(downlinker) == "FINISHED"
    assert (tmp_path / "down" / "dest.bin").read_bytes() == b"0123456789" * 50


def test_lost_data_is_detected(tmp_path, downlinker):
    metadata, *data, eof = capture(tmp_path)
    for pdu in [metadata, *data[:2], *data[3:], eof]:
        downlinker.data_callback(pdu)
    assert state(downlinker) == "CHECKSUM MISMATCH"
    for pdu in [metadata, *data[:-1], eof]:
        downlinker.data_callback(pdu)
    assert state(downlinker) == "SIZE MISMATCH"


def test_lost_metadata_and_lost_eof(tmp_path, downlinker):
    metadata, *data, eof = capture(tmp_path)
    for pdu in [*data, eof]:
        downlinker.data_callback(pdu)
    assert downlinker.current_files() == []
    downlinker.data_callback(metadata)
    downlinker.data_callback(metadata)
    downlinker.timeout()
    assert state(downlinker) == "TIMEOUT" and not downlinker.transactions


def test_interleaved_transactions(tmp_path, downlinker):
    first = capture(tmp_path, b"a" * 250)
    second = capture(tmp_path, b"b" * 250, "other.bin")
    # Same content layout, different transaction: patch the sequence number (last header byte before destination id)
    second = [bytes(pdu[:11]) + b"\x07" + bytes(pdu[12:]) for pdu in second]
    assert PduFactory.from_raw(second[0]).transaction_seq_num.value == 7
    for one, two in zip(first, second):
        downlinker.data_callback(one)
        downlinker.data_callback(two)
    assert [item["state"] for item in downlinker.current_files()] == ["FINISHED", "FINISHED"]
    assert (tmp_path / "down" / "dest.bin").read_bytes() == b"a" * 250
    assert (tmp_path / "down" / "other.bin").read_bytes() == b"b" * 250


def test_garbage_is_discarded(tmp_path, downlinker):
    """Truncated, corrupted, and random PDUs never raise nor leave the storage directory"""
    pdus = capture(tmp_path)
    rng = random.Random(0)
    for _ in range(3000):
        pdu = bytearray(rng.choice(pdus))
        for _ in range(rng.randint(1, 4)):
            pdu[rng.randrange(len(pdu))] = rng.randrange(256)
        downlinker.data_callback(bytes(pdu[: rng.randint(0, len(pdu))] if rng.random() < 0.5 else pdu))
        downlinker.data_callback(rng.randbytes(rng.randint(0, 64)))
    downlinker.timeout()
    assert [path.name for path in tmp_path.iterdir() if path.name != "down"] == []
    assert all(path.is_file() for path in (tmp_path / "down").iterdir())


def test_data_beyond_file_size_is_discarded(tmp_path, downlinker):
    metadata, *data, eof = capture(tmp_path)
    beyond = FileDataPdu(PduFactory.from_raw(data[0]).pdu_header.pdu_conf, FileDataParams(b"x", 1 << 31))
    for pdu in [metadata, *data, bytes(beyond.pack()), eof]:
        downlinker.data_callback(pdu)
    assert state(downlinker) == "FINISHED"
    assert (tmp_path / "down" / "dest.bin").stat().st_size == 500


def test_cancel(tmp_path, downlinker):
    uplinker = CfdpUplinker(Loopback(downlinker), 1, 42, chunk=1, cooldown=0.01)
    source = tmp_path / "source.bin"
    source.write_bytes(b"x" * 1000)
    uplinker.enqueue(str(source), "dest.bin")
    while uplinker.active is None or uplinker.active.seek == 0:
        time.sleep(0.01)
    uplinker.cancel_remove(str(source))
    for _ in range(100):
        if source.exists():
            time.sleep(0.01)
    uplinker.exit()
    assert uplinker.current_files()[-1]["state"] == "CANCELED"
    assert state(downlinker) == "CANCELED"
