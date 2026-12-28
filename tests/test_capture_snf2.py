"""Offline capture, replay and optional report tests. Never opens real USB."""
from contextlib import redirect_stdout, redirect_stderr
import importlib.util
import io
import json
from pathlib import Path
import struct
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import patch
import zlib

SCRIPT = Path(__file__).resolve().parents[1] / 'sniffer_storage' / 'capture_snf2.py'
spec = importlib.util.spec_from_file_location('capture_snf2', SCRIPT)
snf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(snf)


def record(kind, payload, seq=1):
    body = snf.HEADER.pack(0x32464E53, 2, kind, 32, seq, 123, 456, len(payload), 0, 0) + payload
    return body + struct.pack('<I', zlib.crc32(body))


def frame(size):
    return struct.pack('<4H', 43, 65535, 12, size << 6 | 1) + bytes(size - 8)


class UsbError(Exception):
    pass


class MockUsb:
    def __init__(self, events, busy=False):
        self.events = iter(events)
        self.busy = busy
        self.ops = []
        usb = ModuleType('usb')
        usb.core = ModuleType('usb.core')
        usb.util = ModuleType('usb.util')
        usb.core.find = lambda **kw: [self]
        usb.core.USBError = usb.core.USBTimeoutError = UsbError
        usb.util.claim_interface = self.claim
        usb.util.release_interface = lambda dev, n: self.ops.append('release')
        usb.util.dispose_resources = lambda dev: self.ops.append('dispose')
        self.modules = {'usb': usb, 'usb.util': usb.util, 'usb.core': usb.core}

    def claim(self, dev, n):
        self.ops.append('claim')
        if self.busy:
            raise UsbError('busy')

    def get_active_configuration(self):
        return 1

    def ctrl_transfer(self, kind, req, val, index, data, timeout):
        assert (kind, req, index, data) == (0x41, 0x53, 0, b'')
        self.ops.append(val)
        return 0

    def read(self, ep, n, timeout):
        assert (ep, n) == (0x81, 64)
        value = next(self.events)
        if isinstance(value, BaseException):
            raise value
        assert len(value) <= n
        return value


class Capture(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)

    def run_capture(self, path, *args, status=0):
        argv = [str(SCRIPT), '--no-plots', '--output', str(path), *map(str, args)]
        with patch.object(sys, 'argv', argv), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(snf.main(), status)
        return json.loads((path / 'summary.json').read_text())

    def test_tail_and_replay(self):
        # A split stats record arrives while the operator presses Ctrl+C.
        data = record(1, frame(248)) + record(1, frame(256), 3)
        stats = record(2, bytes(64))
        events = [data[i:i+64] for i in range(0, len(data), 64)]
        usb = MockUsb([*events, stats[:64], KeyboardInterrupt(), stats[64:]])
        live, replay = self.base/'live', self.base/'replay'
        with patch.dict(sys.modules, usb.modules):
            result = self.run_capture(live, '--raw-first', '--no-network-report')
        self.assertEqual(usb.ops, ['claim', 1, 0, 'release', 'dispose'])
        self.assertTrue(result['interrupted'])
        self.assertEqual(result['capture_sequence_gaps'], 1)
        self.assertEqual(result['pending_stream_bytes'], 0)
        self.assertEqual(result['frame_budget']['over_256'], 1)
        self.assertEqual(result['frame_budget']['by_sender']['43']['max_bytes_with_fcs'], 258)
        self.assertEqual((live/'raw.snf').read_bytes(), data+stats)
        self.run_capture(replay, '--input', live/'raw.snf', '--no-network-report')
        for name in ['raw.snf', 'frames.jsonl', 'stats.jsonl', 'receipts.csv']:
            self.assertEqual((live/name).read_bytes(), (replay/name).read_bytes())

    def test_busy_interface_not_touched(self):
        usb = MockUsb([], busy=True)
        with patch.dict(sys.modules, usb.modules):
            result = self.run_capture(self.base/'busy', '--no-network-report', status=1)
        self.assertEqual(usb.ops, ['claim', 'dispose'])
        self.assertEqual(result['connection_error'], 'busy')

    def test_corrupt_stream_and_report_error(self):
        data = record(1, frame(40))
        bad = data[:-1] + bytes([data[-1] ^ 1])
        raw = self.base/'log.snf'
        raw.write_bytes(bad + data + data[:18])
        (self.base/'network_report.py').touch()
        mod = ModuleType('network_report')
        mod.report = lambda path: {'by_sender': None}
        with patch.object(snf, '__file__', str(self.base/'capture_snf2.py')), patch.dict(sys.modules, network_report=mod):
            result = self.run_capture(self.base/'out', '--input', raw)
        self.assertEqual(result['frames'], 1)
        self.assertEqual(result['transport_crc_errors'], 1)
        self.assertEqual(result['pending_stream_bytes'], 18)
        self.assertIn('network_report_error', result)
        self.assertEqual(raw.read_bytes(), (self.base/'out/raw.snf').read_bytes())

    def test_srv2_kept_separate(self):
        unit = struct.pack('<5sBH', b'\x01\x02\x03\x04\x05', 18, 123)
        body = struct.pack('<HH', 15, 7) + unit*3 + struct.pack('<hHH', -12, 42, 2) + unit
        datagram = struct.pack('<H', (len(body)+2) << 6 | 5) + body
        inner = struct.pack('<4H', 15, 8, 8+len(datagram), 0) + datagram
        outer = struct.pack('<4H', 15, 65535, 30, (len(inner)+8) << 6 | 2) + inner
        msg = snf.parse_frame(outer)
        self.assertEqual(msg['srv2_receipts'], [dict(peer=18, timestamp=0x0504030201, sequence=123)])
        self.assertEqual(len(msg['srv2_tx_history']), 3)
        self.assertEqual(msg['receipts'], [])


if __name__ == '__main__':
    unittest.main()
