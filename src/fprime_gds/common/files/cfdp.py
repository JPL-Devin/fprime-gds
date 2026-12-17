"""
cfdp.py:

CFDP class 1 (unacknowledged) file uplink and downlink. These are drop-in replacements for the F Prime file protocol
uplinker and downlinker that exchange CFDP PDUs (encoded and decoded by spacepackets) with a deployment running
Svc.Ccsds.CfdpManager. Class 1 has no acknowledgements nor retransmissions, thus a transfer is three steps: a metadata
PDU, the file data PDUs, and an EOF PDU carrying the file checksum.
"""

import logging
import os
import struct
import time

from spacepackets.cfdp import ChecksumType, ConditionCode, PduConfig, TransmissionMode
from spacepackets.cfdp.pdu import EofPdu, FileDataPdu, MetadataParams, MetadataPdu, PduFactory
from spacepackets.cfdp.pdu.file_data import FileDataParams
from spacepackets.util import UnsignedByteField

from fprime_gds.common.files.downlinker import FileDownlinker
from fprime_gds.common.files.helpers import FileStates, TransmitFile, TransmitFileState
from fprime_gds.common.files.uplinker import FileUplinker, FileUplinkerBusyException

LOGGER = logging.getLogger("cfdp")
LOGGER.setLevel(logging.INFO)

# Width of entity ids and transaction sequence numbers in uplinked PDUs; CfdpManager accepts any width whose value fits
ID_WIDTH = 4
# Class 1 has no flow control: PDUs sent back-to-back overflow the receiver. Used when no cooldown is given.
DEFAULT_COOLDOWN = 0.01


def modular_checksum(path):
    """CFDP modular checksum of a file: 32-bit sum of its big-endian 4-byte words, zero padded at the end"""
    total = 0
    with open(path, "rb") as file_handle:
        # Chunks are a multiple of 4 bytes, thus only the last one needs padding
        while chunk := file_handle.read(65536):
            chunk += bytes(-len(chunk) % 4)
            total += sum(word for (word,) in struct.iter_unpack(">I", chunk))
    return total & 0xFFFFFFFF


class CfdpUplinker(FileUplinker):
    """Uplinks queued files as CFDP class 1 transactions. No handshakes are expected back."""

    def __init__(self, file_encoder, local_eid, remote_eid, chunk=FileUplinker.CHUNK_SIZE, cooldown=0.0):
        super().__init__(file_encoder, chunk=chunk, cooldown=cooldown or DEFAULT_COOLDOWN)
        self.local_eid = local_eid
        self.remote_eid = remote_eid

    def start(self, file_obj):
        """Uplink the whole file. Runs to completion on the uplink queue's thread."""
        if self.state != FileStates.IDLE:
            raise FileUplinkerBusyException(f"Currently uplinking file '{self.active.source}'")
        self.state = FileStates.RUNNING
        self.active = file_obj
        self.active.open(TransmitFileState.READ)
        config = PduConfig(
            source_entity_id=UnsignedByteField(self.local_eid, ID_WIDTH),
            dest_entity_id=UnsignedByteField(self.remote_eid, ID_WIDTH),
            transaction_seq_num=UnsignedByteField(self.get_next_sequence(), ID_WIDTH),
            trans_mode=TransmissionMode.UNACKNOWLEDGED,
        )
        metadata = MetadataParams(
            False, ChecksumType.MODULAR, file_obj.size, os.path.basename(file_obj.source), file_obj.destination
        )
        self.send_pdu(MetadataPdu(config, metadata))
        # A cancel from another thread changes the state, which ends the loop early
        while self.state == FileStates.RUNNING and (data := self.active.read(self.chunk)):
            self.send_pdu(FileDataPdu(config, FileDataParams(data, self.active.seek)))
            time.sleep(self.cooldown)
        canceled = self.state != FileStates.RUNNING
        condition = ConditionCode.CANCEL_REQUEST_RECEIVED if canceled else ConditionCode.NO_ERROR
        self.send_pdu(EofPdu(config, modular_checksum(file_obj.source), file_obj.size, condition_code=condition))
        self.active.state = "CANCELED" if canceled else "FINISHED"
        sequence = self.sequence
        self.finish(wait_for_handshake=False)
        self.sequence = sequence  # Transaction sequence numbers are never reused

    def send_pdu(self, pdu):
        """Send a PDU through the file encoder, which frames raw bytes as a file packet"""
        self.file_encoder.data_callback(bytes(pdu.pack()))

    def send_cancel_packet(self):
        """Cancel the active uplink, which emits an EOF (cancel) PDU"""
        self.cancel()


class CfdpDownlinker(FileDownlinker):
    """Receives CFDP class 1 transactions, each written to its own file and verified against the EOF checksum"""

    def __init__(self, directory, timeout=20.0, log_dir=None):
        super().__init__(directory, timeout=timeout, log_dir=log_dir)
        self.log_dir = log_dir if log_dir is not None else directory
        self.transactions = {}  # (source entity id, transaction sequence number) -> TransmitFile

    def data_callback(self, data, sender=None):
        """Process one raw PDU"""
        try:
            pdu = PduFactory.from_raw(data)
            key = (pdu.source_entity_id.value, pdu.transaction_seq_num.value)
        except Exception as exc:
            LOGGER.warning("Discarding malformed CFDP PDU: %s", exc)
            return
        self.timer.restart()
        if isinstance(pdu, MetadataPdu):
            self.handle_metadata(key, pdu)
        elif key not in self.transactions:
            LOGGER.warning("Discarding %s for unknown transaction %s", type(pdu).__name__, key)
        elif isinstance(pdu, FileDataPdu):
            if pdu.offset + len(pdu.file_data) > self.transactions[key].size:
                LOGGER.warning("Discarding file data beyond the file size of transaction %s", key)
                return
            self.transactions[key].write(pdu.file_data, pdu.offset)
            self.transactions[key].seek = pdu.offset + len(pdu.file_data)
        elif isinstance(pdu, EofPdu):
            self.handle_eof(key, pdu)
        else:
            LOGGER.warning("Discarding %s: only CFDP class 1 is supported", type(pdu).__name__)
        if not self.transactions:
            self.timer.stop()

    def handle_metadata(self, key, pdu):
        """Open the destination file of a new transaction"""
        if key in self.transactions:
            LOGGER.warning("Discarding duplicate metadata for transaction %s", key)
            return
        try:
            # File names are decoded lazily: invalid UTF-8 or embedded NUL bytes raise ValueError
            source = pdu.source_file_name
            destination = os.path.join(self.directory, self.sanitize(pdu.dest_file_name or source or ""))
            open(destination, "wb").close()  # Truncate: stale data must not make up for lost PDUs
            file_obj = TransmitFile(source, destination, pdu.file_size, self.log_dir)
            file_obj.open(TransmitFileState.WRITE)
        except (OSError, ValueError) as exc:
            LOGGER.warning("Unable to open file for writing, discarding transaction %s: %s", key, exc)
            return
        LOGGER.info("Transaction %s: receiving %s (%d bytes) to %s", key, file_obj.source, file_obj.size, destination)
        self.transactions[key] = file_obj
        self.files.append(file_obj)

    def handle_eof(self, key, pdu):
        """Close the transaction, verifying the size and checksum of the received file"""
        file_obj = self.transactions.pop(key)
        file_obj.close()
        checksum = int.from_bytes(pdu.file_checksum, "big")
        if pdu.condition_code != ConditionCode.NO_ERROR:
            file_obj.state = "CANCELED"
        elif os.path.getsize(file_obj.destination) != pdu.file_size:
            file_obj.state = "SIZE MISMATCH"
        elif modular_checksum(file_obj.destination) != checksum:
            file_obj.state = "CHECKSUM MISMATCH"
        else:
            file_obj.state = "FINISHED"
        LOGGER.log(
            logging.INFO if file_obj.state == "FINISHED" else logging.WARNING,
            "Transaction %s: %s %s",
            key,
            file_obj.destination,
            file_obj.state,
        )

    def timeout(self):
        """No PDU arrived in a while: close the transactions that never received their EOF"""
        for key, file_obj in list(self.transactions.items()):
            LOGGER.warning("Transaction %s: timeout waiting for EOF", key)
            file_obj.close()
            file_obj.state = "TIMEOUT"
        self.transactions.clear()
