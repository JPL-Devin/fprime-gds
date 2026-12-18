"""
cfdp.py:

Experimental CFDP class 1 (unacknowledged) file uplink and downlink, a "filing" plugin of the F Prime GDS selected by
--filing-selection cfdp. These are drop-in replacements for the F Prime file protocol uplinker and downlinker that
exchange CFDP PDUs (encoded and decoded by spacepackets) with a deployment running Svc.Ccsds.CfdpManager. Class 1 has no acknowledgements nor retransmissions, thus
a transfer is three steps: a metadata PDU, the file data PDUs, and an EOF PDU carrying the file checksum.
"""

import itertools
import logging
import os
import struct
import threading
import time

from spacepackets.cfdp import ChecksumType, ConditionCode, PduConfig, TransmissionMode
from spacepackets.cfdp.pdu import EofPdu, FileDataPdu, GenericPduPacket, MetadataParams, MetadataPdu, PduFactory
from spacepackets.cfdp.pdu.file_data import FileDataParams
from spacepackets.util import UnsignedByteField

from fprime_gds.common.encoders.file_encoder import FileEncoder
from fprime_gds.common.files.downlinker import FileDownlinker
from fprime_gds.common.files.helpers import FileStates, TransmitFile, TransmitFileState
from fprime_gds.common.files.uplinker import FileUplinker, FileUplinkerBusyException
from fprime_gds.common.models.serialize.numerical_types import U32Type
from fprime_gds.common.pipeline.files import Filing
from fprime_gds.common.utils.config_manager import ConfigManager
from fprime_gds.plugin.definitions import gds_plugin_implementation

LOGGER = logging.getLogger("cfdp")
LOGGER.setLevel(logging.INFO)

# Width of entity ids and transaction sequence numbers in uplinked PDUs; CfdpManager accepts any width whose value fits
ID_WIDTH = 4
# Identifies a transaction: (source entity id, transaction sequence number)
TransactionKey = tuple[int, int]
# Class 1 has no flow control: PDUs sent back-to-back overflow the receiver. Lower bound of the uplink cooldown.
MIN_COOLDOWN = 0.01


def modular_checksum(path: str, size: int | None = None) -> int:
    """CFDP modular checksum of the first size bytes of a file (default: all): 32-bit sum of its big-endian 4-byte
    words, zero padded at the end"""
    total = 0
    remaining = os.path.getsize(path) if size is None else size
    with open(path, "rb") as file_handle:
        # Chunks are a multiple of 4 bytes, thus only the last one needs padding
        while remaining > 0 and (chunk := file_handle.read(min(65536, remaining))):
            remaining -= len(chunk)
            chunk += bytes(-len(chunk) % 4)
            total += sum(word for (word,) in struct.iter_unpack(">I", chunk))
    return total & 0xFFFFFFFF


class CfdpUplinker(FileUplinker):
    """Uplinks queued files as CFDP class 1 transactions. No handshakes are expected back, thus only the queueing,
    pausing, and canceling of FileUplinker are reused."""

    def __init__(
        self,
        file_encoder: "PduEncoder",
        local_eid: int,
        remote_eid: int,
        chunk: int = FileUplinker.CHUNK_SIZE,
        cooldown: float = 0.0,
    ):
        super().__init__(file_encoder, chunk=chunk, cooldown=max(cooldown, MIN_COOLDOWN))
        self.local_eid = local_eid
        self.remote_eid = remote_eid
        self.transaction_numbers = itertools.count()  # Not reused within a run of the GDS

    def enqueue(self, filepath: str, destination: str | None = None, packets: list[int] | None = None) -> None:
        """Enqueue a file. CFDP always sends the whole file, thus a packet selection is ignored."""
        if packets:
            LOGGER.warning("Ignoring packet selection for %s: not supported with CFDP", filepath)
        super().enqueue(filepath, destination)

    def start(self, file_obj: TransmitFile) -> None:
        """Uplink the whole file. Runs to completion on the uplink queue's thread."""
        if self.state != FileStates.IDLE:
            raise FileUplinkerBusyException(f"Currently uplinking file '{self.active.source}'")
        self.state = FileStates.RUNNING
        self.active = file_obj
        try:
            file_obj.open(TransmitFileState.READ)
            config = PduConfig(
                source_entity_id=UnsignedByteField(self.local_eid, ID_WIDTH),
                dest_entity_id=UnsignedByteField(self.remote_eid, ID_WIDTH),
                transaction_seq_num=UnsignedByteField(next(self.transaction_numbers), ID_WIDTH),
                trans_mode=TransmissionMode.UNACKNOWLEDGED,
            )
            metadata = MetadataParams(
                closure_requested=False,
                checksum_type=ChecksumType.MODULAR,
                file_size=file_obj.size,
                source_file_name=os.path.basename(file_obj.source),
                dest_file_name=file_obj.destination,
            )
            self.send_pdu(MetadataPdu(config, metadata))
            sent = 0
            # A cancel from another thread changes the state, which ends the loop before the next read
            while self.state == FileStates.RUNNING:
                data = file_obj.read(self.chunk)
                if not data:
                    break
                self.send_pdu(FileDataPdu(config, FileDataParams(data, sent)))
                sent += len(data)
                time.sleep(self.cooldown)
            canceled = self.state != FileStates.RUNNING
            condition = ConditionCode.CANCEL_REQUEST_RECEIVED if canceled else ConditionCode.NO_ERROR
            # A canceled transaction reports the size and checksum of what was sent
            self.send_pdu(EofPdu(config, modular_checksum(file_obj.source, sent), sent, condition_code=condition))
            file_obj.state = "CANCELED" if canceled else "FINISHED"
        except Exception as exc:
            # E.g. names or sizes that do not fit a PDU. The queue must move on to the next file.
            LOGGER.error("Uplink of %s failed: %s", file_obj.source, exc)
            file_obj.state = "ERROR"
        finally:
            self.finish(wait_for_handshake=False)

    def send_pdu(self, pdu: GenericPduPacket) -> None:
        """Send a PDU through the PDU encoder, which frames raw bytes as a file packet"""
        self.file_encoder.data_callback(bytes(pdu.pack()))

    def finish(self, wait_for_handshake: bool = True) -> None:
        """Finish the active uplink. A source that is already gone must not prevent the next uplink."""
        try:
            super().finish(wait_for_handshake)
        except OSError:
            self.state = FileStates.IDLE
            self.queue.busy.release()

    def send_cancel_packet(self) -> None:
        """Cancel the active uplink, whose EOF PDU then carries the cancel. Nothing is sent when no uplink is active."""
        self.cancel()


class CfdpDownlinker(FileDownlinker):
    """Receives CFDP class 1 transactions, each written to the file named by its metadata PDU and verified against the
    EOF size and checksum. Only the file list, storage directory, and timer of FileDownlinker are reused."""

    def __init__(self, directory: str, timeout: float = 20.0, local_eid: int | None = None):
        super().__init__(directory, timeout=timeout)
        self.local_eid = local_eid  # When set, PDUs for other entities are discarded
        self.transactions: dict[TransactionKey, TransmitFile] = {}  # Open transactions and the file each writes
        self.lock = threading.Lock()  # PDUs and timeouts are handled on different threads

    def data_callback(self, data: bytes, sender=None) -> None:
        """Process one raw PDU"""
        try:
            pdu = PduFactory.from_raw(data)
            key = (pdu.source_entity_id.value, pdu.transaction_seq_num.value)
            destination = pdu.dest_entity_id.value
            mode = pdu.transmission_mode
        except Exception as exc:
            LOGGER.warning("Discarding malformed CFDP PDU: %s", exc)
            return
        if self.local_eid is not None and destination != self.local_eid:
            LOGGER.warning("Discarding %s for entity %d", type(pdu).__name__, destination)
            return
        if mode != TransmissionMode.UNACKNOWLEDGED:
            LOGGER.warning("Discarding acknowledged mode %s: only CFDP class 1 is supported", type(pdu).__name__)
            return
        with self.lock:
            self.timer.restart()
            try:
                self.handle_pdu(key, pdu)
            except (OSError, ValueError) as exc:
                LOGGER.warning("Transaction %s: failed handling %s: %s", key, type(pdu).__name__, exc)
                # A failed metadata PDU opened nothing, and one duplicating an open transaction must not end it
                if key in self.transactions and not isinstance(pdu, MetadataPdu):
                    self.close(key, "ERROR")
            if not self.transactions:
                self.timer.stop()

    def handle_pdu(self, key: TransactionKey, pdu: GenericPduPacket) -> None:
        """Dispatch a PDU by type"""
        if isinstance(pdu, MetadataPdu):
            self.handle_metadata(key, pdu)
        elif key not in self.transactions:
            LOGGER.warning("Discarding %s for unknown transaction %s", type(pdu).__name__, key)
        elif isinstance(pdu, FileDataPdu):
            end = pdu.offset + len(pdu.file_data)
            if end > self.transactions[key].size:
                LOGGER.warning("Discarding file data beyond the file size of transaction %s", key)
            else:
                self.transactions[key].write(pdu.file_data, pdu.offset)
                self.transactions[key].seek = end
        elif isinstance(pdu, EofPdu):
            self.handle_eof(key, pdu)
        else:
            LOGGER.warning("Discarding %s: only CFDP class 1 is supported", type(pdu).__name__)

    def handle_metadata(self, key: TransactionKey, pdu: MetadataPdu) -> None:
        """Open the destination file of a new transaction"""
        # File names are decoded lazily: invalid UTF-8 or embedded NUL bytes raise ValueError
        source = pdu.source_file_name
        destination = os.path.join(self.directory, self.sanitize(pdu.dest_file_name or source or ""))
        if key in self.transactions:
            active = self.transactions[key]
            if (active.destination, active.size) == (destination, pdu.file_size):
                LOGGER.warning("Discarding duplicate metadata for transaction %s", key)
                return
            # The sender restarted its numbering: the file data to come belongs to the new file
            self.close(key, "ABANDONED")
        open(destination, "wb").close()  # Truncate: stale data must not make up for lost PDUs
        file_obj = TransmitFile(source, destination, pdu.file_size)
        file_obj.open(TransmitFileState.WRITE)
        LOGGER.info("Transaction %s: receiving %s (%d bytes) to %s", key, source, file_obj.size, destination)
        self.transactions[key] = file_obj
        self.files.append(file_obj)

    def handle_eof(self, key: TransactionKey, pdu: EofPdu) -> None:
        """Close the transaction, verifying the size and checksum of the received file"""
        file_obj = self.transactions[key]
        file_obj.close()  # Flush before the size and checksum are read back
        checksum = int.from_bytes(pdu.file_checksum, "big")
        if pdu.condition_code != ConditionCode.NO_ERROR:
            state = "CANCELED"
        elif {pdu.file_size, os.path.getsize(file_obj.destination)} != {file_obj.size}:  # EOF, received, metadata
            state = "SIZE MISMATCH"
        elif modular_checksum(file_obj.destination) != checksum:
            state = "CHECKSUM MISMATCH"
        else:
            state = "FINISHED"
        self.close(key, state)

    def close(self, key: TransactionKey, state: str) -> None:
        """Close a transaction in the given final state"""
        file_obj = self.transactions.pop(key)
        file_obj.close()
        file_obj.state = state
        level = logging.INFO if state == "FINISHED" else logging.WARNING
        LOGGER.log(level, "Transaction %s: %s %s", key, file_obj.destination, state)

    def timeout(self) -> None:
        """No PDU arrived in a while: close the transactions that never received their EOF"""
        with self.lock:
            for key in list(self.transactions):
                self.close(key, "TIMEOUT")


class PduEncoder:
    """Stands in for the file encoder of the pipeline: frames PDUs as file packets and sends them to its consumers"""

    def __init__(self, file_encoder: FileEncoder):
        self.file_encoder = file_encoder

    def data_callback(self, data: bytes, sender=None) -> None:
        """Frame and send one raw PDU"""
        descriptor = ConfigManager().get_type("ComCfg.Apid")("FW_PACKET_FILE")
        length = ConfigManager().get_config("msg_len")()
        length.val = descriptor.getSize() + len(data)
        self.file_encoder.send_to_all(
            U32Type(0x5A5A5A5A).serialize() + length.serialize() + descriptor.serialize() + data
        )


class CfdpFiling(Filing):
    """Filing plugin supplying the CFDP uplinker and downlinker to the standard pipeline"""

    def __init__(self, local_eid: int, remote_eid: int):
        super().__init__()
        self.local_eid = local_eid
        self.remote_eid = remote_eid
        self.cfdp_uplinker = None
        self.cfdp_downlinker = None

    def setup_file_handling(
        self, down_store, file_encoder, file_decoder, distributor, log_dir, cooldown=0.5, chunk=256,
    ):
        """Sets up CFDP file handling. See Filing.setup_file_handling. Per-file downlink logs are not written."""
        os.makedirs(down_store, exist_ok=True)
        self.cfdp_uplinker = CfdpUplinker(
            PduEncoder(file_encoder), self.local_eid, self.remote_eid, cooldown=cooldown, chunk=chunk
        )
        self.cfdp_downlinker = CfdpDownlinker(down_store, local_eid=self.local_eid)
        # PDUs are decoded by the downlinker: the file decoder must forward them unparsed
        file_decoder.decode_api = lambda data: [data]
        file_decoder.register(self.cfdp_downlinker)

    @property
    def uplinker(self) -> CfdpUplinker:
        return self.cfdp_uplinker

    @property
    def downlinker(self) -> CfdpDownlinker:
        return self.cfdp_downlinker

    @classmethod
    def get_name(cls) -> str:
        """Name of this plugin"""
        return "cfdp"

    @classmethod
    def get_arguments(cls) -> dict:
        """Arguments of this plugin"""
        return {
            ("--cfdp-local-eid",): {
                "dest": "local_eid",
                "type": int,
                "default": None,
                "help": "CFDP entity id of the GDS. Downlinks must be sent to it. Required with CFDP.",
            },
            ("--cfdp-remote-eid",): {
                "dest": "remote_eid",
                "type": int,
                "default": None,
                "help": "CFDP entity id of the deployment (CfdpManager's LocalEid parameter). Required with CFDP.",
            },
        }

    @classmethod
    def check_arguments(cls, local_eid, remote_eid) -> None:
        """Both entity ids are required"""
        if local_eid is None or remote_eid is None:
            raise ValueError("--cfdp-local-eid and --cfdp-remote-eid are required with --filing-selection cfdp")

    @classmethod
    @gds_plugin_implementation
    def register_filing_plugin(cls):
        """Register this plugin"""
        return cls
