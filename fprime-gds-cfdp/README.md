# fprime-gds-cfdp

Experimental CFDP class 1 (unacknowledged) file uplink and downlink for the F´ GDS, with a deployment running
`Svc.Ccsds.CfdpManager`. It is a `filing` plugin: it replaces the F´ file protocol in the standard pipeline, thus in
the web UI, `fprime-cli`, and the integration test API. It may change.

## Usage

```
pip install fprime-gds-cfdp
fprime-gds --filing-selection cfdp --cfdp-local-eid LOCAL_EID --cfdp-remote-eid REMOTE_EID
```

`LOCAL_EID` is the entity id of the GDS and `REMOTE_EID` is CfdpManager's `LocalEid` parameter. Downlinks must be sent
to `LOCAL_EID`: PDUs for other entities are discarded. Without `--filing-selection cfdp` the GDS keeps using the F´
file protocol.

## Behavior

Class 1 has no retransmission: an uplink is `FINISHED` once sent (`CANCELED` or `ERROR` otherwise), and a downlink ends
as `FINISHED`, `CANCELED`, `SIZE MISMATCH`, `CHECKSUM MISMATCH`, `ERROR` (file could not be written), `ABANDONED` (its
transaction number was reused for another file), or `TIMEOUT` (EOF not received, and no CFDP PDU for 20 seconds).
Uplink is not acknowledged, thus the uplink cooldown (`--file-uplink-cooldown`) is at least 0.01 s to avoid overflowing
the deployment. Per-file downlink logs are not written. CFDP class 2 is not supported.

## Tests

```
pip install -e ".[test]"
pytest
```
