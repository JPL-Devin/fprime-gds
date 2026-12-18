"""Tests of CFDP class 1 uplink and downlink: the uplinker's PDUs are looped back into the downlinker"""

import random
import time

import pytest
from spacepackets.cfdp import ChecksumType, ConditionCode, TransmissionMode
from spacepackets.cfdp.pdu import EofPdu, FileDataPdu, MetadataPdu, PduFactory
from spacepackets.cfdp.pdu.file_data import FileDataParams

from fprime_gds.common.decoders.file_decoder import FileDecoder
from fprime_gds.common.encoders.file_encoder import FileEncoder
from fprime_gds.common.files.helpers import CFDPChecksum
from fprime_gds.common.handlers import DataHandler
from fprime_gds.executables.cli import ParserBase, PluginArgumentParser
from fprime_gds.plugin.system import Plugins
from fprime_gds_cfdp.cfdp import MIN_COOLDOWN, CfdpDownlinker, CfdpFiling, CfdpUplinker, modular_checksum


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
    downlinker = CfdpDownlinker(str(tmp_path / "down"), local_eid=42)
    yield downlinker
    downlinker.timer.stop()


@pytest.fixture
def uplinker(downlinker):
    uplinker = CfdpUplinker(Loopback(downlinker), 1, 42, chunk=100, cooldown=0)
    yield uplinker
    uplinker.exit()


@pytest.mark.parametrize("size", [0, 1, 99, 100, 101, 12345])
def test_round_trip(tmp_path, uplinker, downlinker, size):
    """Files of any size, including empty and chunk-boundary ones, arrive intact"""
    content = random.Random(size).randbytes(size)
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
    assert {pdu.pdu_header.pdu_conf.trans_mode for pdu in pdus} == {TransmissionMode.UNACKNOWLEDGED}
    metadata, *data, eof = pdus
    assert isinstance(metadata, MetadataPdu) and isinstance(eof, EofPdu)
    assert (metadata.closure_requested, metadata.checksum_type) == (False, ChecksumType.MODULAR)
    assert (metadata.file_size, metadata.source_file_name) == (size, "source.bin")
    assert metadata.dest_file_name == "/some/dir/dest.bin"
    assert [(type(pdu), pdu.offset) for pdu in data] == [(FileDataPdu, 100 * index) for index in range(len(data))]
    assert (eof.file_size, eof.condition_code) == (size, ConditionCode.NO_ERROR)


def test_transaction_sequence_numbers_increase(tmp_path, uplinker):
    for expected in range(3):
        source = tmp_path / "source.bin"
        source.write_bytes(b"data")
        uplink(uplinker, source, "dest.bin")
        assert PduFactory.from_raw(uplinker.file_encoder.pdus[-1]).transaction_seq_num.value == expected


def test_modular_checksum(tmp_path):
    """The whole-file checksum matches the incremental one used by the F Prime protocol"""
    content = random.Random(0).randbytes(70001)
    (tmp_path / "file.bin").write_bytes(content)
    expected = CFDPChecksum()
    expected.update(content, 0)
    assert modular_checksum(tmp_path / "file.bin") == expected.value


def capture(tmp_path, content=b"0123456789" * 50, destination="dest.bin"):
    """PDUs of an uplink of the given content: metadata, 5 file data, EOF"""
    uplinker = CfdpUplinker(Loopback(), 1, 42, chunk=100)
    source = tmp_path / "source.bin"
    source.write_bytes(content)
    try:
        uplink(uplinker, source, destination)
    finally:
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
    downlinker.timeout()
    assert state(downlinker) == "TIMEOUT" and not downlinker.transactions
    assert len(downlinker.current_files()) == 1


def test_duplicate_metadata_keeps_received_data(tmp_path, downlinker):
    metadata, *data, eof = capture(tmp_path)
    for pdu in [metadata, data[0], metadata, *data[1:], eof]:
        downlinker.data_callback(pdu)
    assert state(downlinker) == "FINISHED" and len(downlinker.current_files()) == 1
    assert (tmp_path / "down" / "dest.bin").read_bytes() == b"0123456789" * 50


def test_reused_transaction_number_starts_a_new_file(tmp_path, downlinker):
    """A sender that restarted reuses numbers: its file must not end up under the name of the unfinished one"""
    old = capture(tmp_path, b"a" * 500, "old.bin")
    new = capture(tmp_path, b"b" * 250, "new.bin")
    for pdu in [*old[:3], *new]:
        downlinker.data_callback(pdu)
    assert [item["state"] for item in downlinker.current_files()] == ["ABANDONED", "FINISHED"]
    assert (tmp_path / "down" / "new.bin").read_bytes() == b"b" * 250


def test_eof_size_must_match_metadata(tmp_path, downlinker):
    metadata, *long_data, _ = capture(tmp_path, b"a" * 500)
    _, *short_data, short_eof = capture(tmp_path, b"a" * 100)
    for data in (short_data, long_data):  # Received size differs from the metadata, then only the EOF size does
        for pdu in [metadata, *data, short_eof]:
            downlinker.data_callback(pdu)
        assert state(downlinker) == "SIZE MISMATCH"


def test_pdus_for_other_entities_are_discarded(tmp_path):
    downlinker = CfdpDownlinker(str(tmp_path), local_eid=7)
    for pdu in capture(tmp_path):
        downlinker.data_callback(pdu)
    assert downlinker.current_files() == []


def test_failed_uplink_does_not_block_the_queue(tmp_path, uplinker):
    """A destination too long for a metadata PDU fails that file only"""
    source = tmp_path / "source.bin"
    source.write_bytes(b"data")
    assert uplink(uplinker, source, "d" * 300)["state"] == "ERROR"
    source.write_bytes(b"data")
    assert uplink(uplinker, source, "dest.bin")["state"] == "FINISHED"


def test_missing_source_does_not_block_the_queue(tmp_path, uplinker):
    source = tmp_path / "source.bin"
    source.write_bytes(b"data")
    uplinker.enqueue(str(source), "first.bin")
    uplinker.enqueue(str(source), "second.bin")  # The first uplink removes the source
    other = tmp_path / "other.bin"
    other.write_bytes(b"data")
    assert uplink(uplinker, other, "third.bin")["state"] == "FINISHED"
    assert [entry["state"] for entry in uplinker.current_files()] == ["FINISHED", "ERROR", "FINISHED"]


def test_packet_selection_is_ignored(tmp_path, uplinker, downlinker, caplog):
    source = tmp_path / "source.bin"
    source.write_bytes(b"a" * 500)
    uplinker.enqueue(str(source), "dest.bin", packets=[1])
    other = tmp_path / "other.bin"
    other.write_bytes(b"data")
    uplink(uplinker, other, "other.bin")  # Waits for the queue
    assert (tmp_path / "down" / "dest.bin").read_bytes() == b"a" * 500
    assert uplinker.current_files()[0]["state"] == "FINISHED"
    assert "Ignoring packet selection" in caplog.text


def test_acknowledged_mode_is_discarded(tmp_path, downlinker):
    for raw in capture(tmp_path):
        pdu = PduFactory.from_raw(raw)
        pdu.pdu_header.pdu_conf.trans_mode = TransmissionMode.ACKNOWLEDGED
        downlinker.data_callback(bytes(pdu.pack()))
    assert downlinker.current_files() == []


def test_file_error_closes_the_transaction(tmp_path, downlinker):
    metadata, *_, eof = capture(tmp_path)
    downlinker.data_callback(metadata)
    (tmp_path / "down" / "dest.bin").unlink()
    downlinker.data_callback(eof)
    assert state(downlinker) == "ERROR"
    assert not downlinker.transactions


def test_cooldown_has_a_lower_bound():
    uplinkers = [CfdpUplinker(Loopback(), 1, 42, cooldown=cooldown) for cooldown in (0, 0.5)]
    cooldowns = [uplinker.cooldown for uplinker in uplinkers]
    for uplinker in uplinkers:
        uplinker.exit()
    assert cooldowns == [MIN_COOLDOWN, 0.5]


def test_pipeline_wiring(tmp_path):
    """The installed plugin is selected from the command line, and the file coders carry PDUs unparsed"""

    class Distributor:
        def register(self, *_):
            pass

    class Sender(DataHandler):
        def data_callback(self, data, sender=None):
            self.sent = data

    system = Plugins(["filing"])
    arguments = ["--filing-selection", "cfdp", "--cfdp-local-eid", "1", "--cfdp-remote-eid", "42"]
    ParserBase.parse_args([PluginArgumentParser(system)], arguments=arguments)
    filing, encoder, decoder, sender = system.get_selected_class("filing")(), FileEncoder(), FileDecoder(), Sender()
    assert type(filing) is CfdpFiling
    encoder.register(sender)
    filing.setup_file_handling(str(tmp_path), encoder, decoder, Distributor(), None)
    try:
        assert isinstance(filing.uplinker, CfdpUplinker) and isinstance(filing.downlinker, CfdpDownlinker)
        assert (filing.uplinker.local_eid, filing.uplinker.remote_eid, filing.downlinker.local_eid) == (1, 42, 1)
        assert decoder.decode_api(b"\x01\x02\x03") == [b"\x01\x02\x03"]
        filing.uplinker.file_encoder.data_callback(b"\x01\x02\x03")
        assert sender.sent.hex() == "5a5a5a5a000000050003010203"
    finally:
        filing.uplinker.exit()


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
    try:
        for _ in range(500):
            if uplinker.active is None or uplinker.active.seek == 0:
                time.sleep(0.01)
        uplinker.cancel_remove(str(source))
        for _ in range(100):
            if source.exists():
                time.sleep(0.01)
    finally:
        uplinker.exit()
    assert uplinker.current_files()[-1]["state"] == "CANCELED"
    assert state(downlinker) == "CANCELED"
    # The EOF reports what was sent
    *data, eof = [PduFactory.from_raw(pdu) for pdu in uplinker.file_encoder.pdus[1:]]
    assert 0 < eof.file_size == len(data) < 1000
    assert int.from_bytes(eof.file_checksum, "big") == modular_checksum(tmp_path / "down" / "dest.bin")
