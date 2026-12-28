#!/usr/bin/env python3
"""SNF2 receiver based on the team's capture.py. No RF transmission.

Keep the original script and optional network_report.py side by side.
--raw-first stores USB bytes before decoding to reduce capture-time latency.
"""
import argparse
import csv
import json
import math
from pathlib import Path
import struct
import sys
import time
import zlib

HEADER = struct.Struct('<IBBHIIQHHI')
MAGIC = b'SNF2'
STATS = ('rx_good', 'rx_error', 'rx_timeout', 'rx_oversize', 'rx_short',
         'rx_max_bytes', 'spi_errors', 'captured', 'queued', 'queue_drops',
         'queue_high_water', 'usb_records_queued', 'usb_send_failures', 'max_wait_ms',
         'syslink_ore', 'syslink_checksum')


class Decoder:
    def __init__(self):
        self.buffer = bytearray()
        self.crc_errors = self.discarded_bytes = 0

    def feed(self, data):
        self.buffer.extend(data)
        while len(self.buffer) >= HEADER.size:
            at = self.buffer.find(MAGIC)
            if at < 0:
                drop = len(self.buffer) - 3
                self.discarded_bytes += drop
                del self.buffer[:drop]
                return
            if at:
                self.discarded_bytes += at
                del self.buffer[:at]
            if len(self.buffer) < HEADER.size:
                return
            h = HEADER.unpack_from(self.buffer)
            _, version, kind, hs, seq, tick, rx, size, reserved, drops = h
            if version != 2 or kind not in (1, 2) or hs != HEADER.size or size > 510 or reserved:
                self.discarded_bytes += 1
                del self.buffer[0]
                continue
            end = hs + size
            if len(self.buffer) < end + 4:
                return
            if zlib.crc32(self.buffer[:end]) != struct.unpack_from('<I', self.buffer, end)[0]:
                self.crc_errors += 1
                self.discarded_bytes += 1
                del self.buffer[0]
                continue
            payload = bytes(self.buffer[hs:end])
            del self.buffer[:end + 4]
            yield dict(kind=kind, capture_seq=seq, tick_ms=tick,
                       rx_timestamp=rx, queue_drops=drops, payload=payload)


def parse_frame(data):
    if len(data) < 8:
        raise ValueError('short UWB header')
    src, dst, seq, control = struct.unpack_from('<4H', data)
    length, kind = control >> 6, control & 63
    if length != len(data):
        raise ValueError('UWB length mismatch')
    row = dict(src=src, dst=dst, outer_seq=seq, type=kind, bytes=length,
               raw_hex=data.hex(), receipts=[], datagrams=[])
    if kind != 2:
        return row
    if len(data) < 16:
        raise ValueError('short ranging header')
    inner_src, inner_seq, inner_size, bloom = struct.unpack_from('<4H', data, 8)
    if inner_src != src or inner_size < 8 or inner_size > len(data) - 8:
        raise ValueError('invalid ranging header')
    row.update(range_seq=inner_seq, range_filter=bloom)
    pos, end = 16, 8 + inner_size
    while pos < end:
        if pos + 2 > end:
            raise ValueError('short datagram header')
        word, = struct.unpack_from('<H', data, pos)
        dtype, size = word & 63, word >> 6
        if size < 2 or pos + size > end:
            raise ValueError('invalid datagram length')
        body = data[pos + 2:pos + size]
        row['datagrams'].append(dict(type=dtype, bytes=size))
        if dtype == 2:
            if len(body) not in (12, 14):
                raise ValueError('unexpected XYZV length')
            vx, vy, rate, z, keep, stage = struct.unpack_from('<hhfHBb', body)
            if not math.isfinite(rate) or keep > 1:
                raise ValueError('invalid XYZV')
            row['state'] = dict(vx_m_s=vx / 100, vy_m_s=vy / 100,
                                yaw_rate_rad_s=rate, z_m=z / 100,
                                keep_flying=bool(keep), stage=stage,
                                vz_m_s=struct.unpack_from('<h', body, 12)[0] / 100
                                if len(body) == 14 else None)
        elif dtype == 5:
            # SRv2 has three packed 8-byte TX stamps and a 34-byte header.
            # Keep SRv2 feedback separate from the legacy DSR analysis.
            if len(body) < 34:
                row['srv2_error'] = 'short header'
            else:
                node, seq = struct.unpack_from('<HH', body)
                length, = struct.unpack_from('<H', body, 30)
                if node != src or not 34 <= length <= len(body) or (length - 34) % 8:
                    row['srv2_error'] = 'unknown layout'
                else:
                    row['srv2_seq'] = seq
                    row['srv2_tx_history'], row['srv2_receipts'] = [], []
                    for at in (*range(4, 28, 8), *range(34, length, 8)):
                        stamp, peer, number = struct.unpack_from('<5sBH', body, at)
                        field = 'srv2_tx_history' if at < 28 else 'srv2_receipts'
                        row[field].append(dict(timestamp=int.from_bytes(stamp, 'little'),
                                               peer=peer, sequence=number))
        elif dtype == 6:
            if len(body) < 38:
                raise ValueError('short DSR header')
            dsr_src, dsr_seq = struct.unpack_from('<HH', body)
            dsr_size, = struct.unpack_from('<H', body, 34)
            if dsr_src != src or dsr_size < 38 or dsr_size > len(body) or (dsr_size - 38) % 8:
                raise ValueError('invalid DSR layout')
            row['dsr_seq'] = dsr_seq
            row['tx_history'] = [dict(timestamp=int.from_bytes(body[i:i + 8], 'little'),
                                      sequence=struct.unpack_from('<H', body, i + 8)[0])
                                 for i in (4, 14, 24)]
            for at in range(38, dsr_size, 8):
                stamp, peer, receipt_seq = struct.unpack_from('<5sBH', body, at)
                row['receipts'].append(dict(peer=peer, sequence=receipt_seq,
                                            timestamp=int.from_bytes(stamp, 'little')))
        elif dtype == 9:
            if len(body) != 14:
                raise ValueError('unexpected distance telemetry length')
            ver, flags, source, target, cm, mseq, tick = struct.unpack('<BBHHhHI', body)
            row['distance'] = dict(version=ver, valid=bool(flags & 1),
                                   cached=bool(flags & 2), source=source, target=target,
                                   meters=cm / 100, measurement_seq=mseq, measurement_ms=tick)
        pos += size
    return row


class FrameBudget:
    """Count observed outer lengths including the two radio FCS bytes.

    The legacy Boot window covers every incoming UWB frame, even if its
    payload is not recognized by the ranging decoder.
    """
    def __init__(self):
        self.max_bytes = self.over_256 = self.total = 0
        self.by_sender = {}
        self.counts = {'dsr': {}, 'srv2': {}}

    def observe(self, payload):
        self.total += 1
        size = len(payload) + 2
        self.max_bytes = max(self.max_bytes, size)
        self.over_256 += size > 256
        if len(payload) < 8:
            return
        sender = str(struct.unpack_from('<H', payload)[0])
        info = self.by_sender.setdefault(sender, dict(max_bytes_with_fcs=0, over_256=0))
        info['max_bytes_with_fcs'] = max(size, info['max_bytes_with_fcs'])
        info['over_256'] += size > 256

    def decoded(self, frame):
        for kind, key in (('dsr', 'receipts'), ('srv2', 'srv2_receipts')):
            if kind + '_seq' in frame:
                n = len(frame[key])
                counts = self.counts[kind]
                counts[n] = counts.get(n, 0) + 1

    def summary(self):
        return dict(observed=self.total, max_bytes_with_fcs=self.max_bytes,
                    over_256=self.over_256, by_sender=self.by_sender,
                    receipt_counts=self.counts)


class Sequence:
    def __init__(self):
        self.last = None
        self.received = self.missing = self.duplicates = self.rebases = 0

    def add(self, seq, bits=16):
        self.received += 1
        if self.last is not None:
            delta = (seq - self.last) & ((1 << bits) - 1)
            if not delta:
                self.duplicates += 1
                return
            if delta < 1 << (bits - 1):
                self.missing += delta - 1
            else:
                self.rebases += 1
        self.last = seq


def address_ranges(addresses):
    groups = []
    for n in sorted(set(map(int, addresses))):
        if groups and n == groups[-1][1] + 1:
            groups[-1][1] = n
        else:
            groups.append([n, n])
    return ' '.join(str(a) if a == b else f'{{{a},{b}}}' for a, b in groups)


class DsrGaps:
    def __init__(self):
        self.last = None
        self.tx = self.missed = self.unknown = 0

    def add(self, seq, history):
        previous, self.last = self.last, seq
        if previous is None:
            return
        step = (seq - previous) & 0xffff
        if not 1 < step < 32768:
            return
        # Only the interval covered by the sender's TX completion history
        # can distinguish a missing completion from an unobserved transmission.
        ages = {(seq - h['sequence']) & 0xffff for h in history if h['timestamp']}
        ages = {age for age in ages if 0 < age < 32768}
        covered = min(step - 1, max(ages, default=0))
        missed = sum(age <= covered for age in ages)
        self.missed += missed
        self.tx += covered - missed
        self.unknown += step - 1 - covered


def plot_losses(peers, path):
    from matplotlib.figure import Figure
    fig = Figure(figsize=(10, 5), layout='constrained')
    for ax, key, title, color in zip(fig.subplots(1, 2),
            ('suspected_tx_failures', 'sniffer_misses'),
            ('Suspected TX failures', 'Sniffer misses (TX or receipt)'),
            ('#be542e', '#187889')):
        rows = sorted(((v[key], int(k)) for k, v in peers.items() if v[key]),
                      key=lambda row: (-row[0], row[1]))[:10]
        bars = ax.barh([f'ID {i}' for _, i in rows], [n for n, _ in rows], color=color)
        ax.bar_label(bars, padding=4)
        ax.invert_yaxis()
        ax.margins(x=0.2)
        ax.set(title=title, xlabel='Count')
        if not rows:
            ax.text(.5, .5, 'No classified events', ha='center', transform=ax.transAxes)
    unknown = sum(p['unclassified_dsr_gaps'] for p in peers.values())
    fig.suptitle(f'DSR sequence gaps | Top 10 per category | Unclassified: {unknown}')
    fig.savefig(path, dpi=160)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--input', type=Path, help='Re-analyze raw .snf instead of USB')
    ap.add_argument('--duration', type=float, default=60)
    ap.add_argument('--device-index', type=int, default=0)
    ap.add_argument('--output', type=Path, required=True, help='New output directory')
    ap.add_argument('--raw-first', action='store_true', help='Decode after releasing USB')
    ap.add_argument('--no-plots', action='store_true')
    ap.add_argument('--no-network-report', action='store_true')
    args = ap.parse_args()
    if args.input and not args.input.is_file():
        ap.error('Input file does not exist')
    if not math.isfinite(args.duration) or args.duration <= 0 or args.device_index < 0:
        ap.error('Invalid duration or device index')
    args.output.mkdir(parents=True, exist_ok=False)
    decoder, capture_seq = Decoder(), Sequence()
    budget = FrameBudget()
    peers, stats, senders = {}, [], set()
    frames = malformed = records = 0
    error = None
    dev = None
    claimed = False
    active = False
    last_full = False
    started = last_print = time.monotonic()
    interrupted = False
    with (args.output / 'raw.snf').open('wb') as raw, \
         (args.output / 'frames.jsonl').open('w') as decoded, \
         (args.output / 'stats.jsonl').open('w') as statfile, \
         (args.output / 'receipts.csv').open('w', newline='') as receiptfile:
        writer = csv.writer(receiptfile)
        writer.writerow(['observer_tick_ms', 'reporter', 'reporter_dsr_seq',
                         'peer', 'peer_dsr_sequence', 'peer_rx_timestamp'])
        def accept(chunk, replay=False):
            nonlocal frames, malformed, records
            if not replay:
                raw.write(chunk)
                if not args.input and args.raw_first:
                    return
            for rec in decoder.feed(chunk):
                records += 1
                payload = rec.pop('payload')
                if rec['kind'] == 2:
                    if len(payload) not in (56, 64):
                        malformed += 1
                        continue
                    rec.update(zip(STATS, struct.unpack('<14I' if len(payload) == 56 else '<16I', payload)))
                    stats.append(rec)
                    statfile.write(json.dumps(rec) + '\n')
                    continue
                budget.observe(payload)
                capture_seq.add(rec['capture_seq'], 32)
                try:
                    frame = parse_frame(payload)
                except (ValueError, struct.error) as exc:
                    malformed += 1
                    decoded.write(json.dumps(dict(**rec, error=str(exc), raw_hex=payload.hex())) + '\n')
                    continue
                budget.decoded(frame)
                rec.update(frame)
                senders.add(frame['src'])
                frames += 1
                if 'range_seq' in frame:
                    key = str(frame['src'])
                    if key not in peers:
                        peers[key] = dict(sequence=Sequence(), gaps=DsrGaps(), first_ms=rec['tick_ms'],
                                          last_ms=rec['tick_ms'], max_gap_ms=0, xyzv_frames=0, dsr_frames=0)
                    peer = peers[key]
                    if 'dsr_seq' in frame:
                        peer['gaps'].add(frame['dsr_seq'], frame['tx_history'])
                    delta = (rec['tick_ms'] - peer['last_ms']) & 0xffffffff
                    if delta < 0x80000000:
                        peer['max_gap_ms'] = max(peer['max_gap_ms'], delta)
                    peer['last_ms'] = rec['tick_ms']
                    peer['sequence'].add(frame['range_seq'])
                    peer['xyzv_frames'] += 'state' in frame
                    peer['dsr_frames'] += 'dsr_seq' in frame
                decoded.write(json.dumps(rec) + '\n')
                for receipt in frame['receipts']:
                    writer.writerow([rec['tick_ms'], frame['src'], frame.get('dsr_seq'),
                                     receipt['peer'], receipt['sequence'], receipt['timestamp']])
        try:
            if args.input:
                with args.input.open('rb') as source:
                    for chunk in iter(lambda: source.read(65536), b''):
                        accept(chunk)
            else:
                import usb.core
                import usb.util
                devices = list(usb.core.find(find_all=True, idVendor=0x0483, idProduct=0x5740))
                if args.device_index >= len(devices):
                    raise RuntimeError('USB device not found')
                dev = devices[args.device_index]
                # Do not reset an active configuration or switch an interface
                # owned by a different capture or OTA process.
                try:
                    dev.get_active_configuration()
                except usb.core.USBError:
                    dev.set_configuration()
                usb.util.claim_interface(dev, 0)
                claimed = True
                # Interface-recipient request reaches the class Setup handler.
                # Fail immediately on old firmware instead of collecting corrupt data.
                dev.ctrl_transfer(0x41, 0x53, 1, 0, b'', timeout=1000)
                active = True
                started = last_print = time.monotonic()
                while time.monotonic() - started < args.duration:
                    try:
                        chunk = bytes(dev.read(0x81, 64, timeout=200))
                        last_full = len(chunk) == 64
                        accept(chunk)
                    except usb.core.USBTimeoutError:
                        pass
                    if time.monotonic() - last_print >= 1:
                        last_print = time.monotonic()
                        raw.flush()
                        if args.raw_first:
                            print(f"USB bytes stored={raw.tell()}", flush=True)
                            continue
                        st = stats[-1] if stats else {}
                        print(f"frames={frames} peers={len(peers)} qdrop={st.get('queue_drops')} "
                              f"usb_fail={st.get('usb_send_failures')} crc={decoder.crc_errors}")
        except KeyboardInterrupt:
            interrupted = True
        except Exception as exc:
            error = str(exc)
        finally:
            if dev is not None and claimed:
                try:
                    # A 64-byte USB packet may end mid-record. Only finish the
                    # current transfer, with a hard cap even on a busy link.
                    if active and not error and last_full:
                        deadline = time.monotonic() + 0.025
                        for _ in range(9):
                            if time.monotonic() >= deadline or (not args.raw_first and not decoder.buffer):
                                break
                            try:
                                chunk = bytes(dev.read(0x81, 64, timeout=5))
                            except usb.core.USBError:
                                break
                            accept(chunk)
                            if len(chunk) < 64:
                                break
                finally:
                    try:
                        dev.ctrl_transfer(0x41, 0x53, 0, 0, b'', timeout=500)
                    except usb.core.USBError:
                        pass
                    try:
                        usb.util.release_interface(dev, 0)
                    except usb.core.USBError:
                        pass
                    finally:
                        usb.util.dispose_resources(dev)
            elif dev is not None:
                usb.util.dispose_resources(dev)
        if args.raw_first and not args.input:
            raw.flush()
            with (args.output / 'raw.snf').open('rb') as source:
                for chunk in iter(lambda: source.read(65536), b''):
                    accept(chunk, replay=True)
    by_address = {}
    for address, peer in peers.items():
        seq = peer.pop('sequence')
        gaps = peer.pop('gaps')
        peer.update(suspected_tx_failures=gaps.tx, sniffer_misses=gaps.missed,
                    unclassified_dsr_gaps=gaps.unknown)
        elapsed = (peer['last_ms'] - peer['first_ms']) & 0xffffffff
        by_address[address] = dict(**peer, received=seq.received,
            missing_sequence_numbers=seq.missing, duplicates=seq.duplicates,
            rebases_or_reordering=seq.rebases,
            observed_hz=(seq.received - 1) * 1000 / elapsed if 0 < elapsed < 0x80000000 else None)
    deltas = None
    stats_reset = False
    if len(stats) >= 2:
        counters = [k for k in STATS if all(k in row for row in stats) and k not in
                    ('rx_max_bytes', 'queue_high_water', 'max_wait_ms')]
        stats_reset = any(b[k] < a[k] for a, b in zip(stats, stats[1:]) for k in counters)
        if not stats_reset:
            deltas = {k: stats[-1][k] - stats[0][k] for k in counters}
            deltas['window_ms'] = (stats[-1]['tick_ms'] - stats[0]['tick_ms']) & 0xffffffff
    result = dict(frames=frames, records=records, malformed_frames=malformed,
        frame_budget=budget.summary(),
        transport_crc_errors=decoder.crc_errors, discarded_stream_bytes=decoder.discarded_bytes,
        pending_stream_bytes=len(decoder.buffer), capture_sequence_gaps=capture_seq.missing,
        capture_rebases=capture_seq.rebases, by_address=by_address,
        device_counter_deltas=deltas, device_counter_reset=stats_reset,
        first_device_stats=stats[0] if stats else None,
        last_device_stats=stats[-1] if stats else None,
        connection_error=error, interrupted=interrupted,
        warning='Sequence gaps are observer gaps, NOT a proven RF packet-loss rate. '
                'They also include sender prepare/arm failures, receiver blind time, '
                'sniffer queue/USB loss, reset, and capture pauses.')
    result.update(sender_ids=sorted(senders), sender_ranges=address_ranges(senders))
    # Preserve the primary result even when a private report module or
    # optional plotting dependency is unavailable.
    summary_path = args.output / 'summary.json'
    summary_path.write_text(json.dumps(result, indent=2) + '\n')
    network = result['network'] = {}
    if not args.no_network_report and Path(__file__).with_name("network_report.py").is_file():
        try:
            if __package__:
                from .network_report import report
            else:
                from network_report import report
            network = report(args.output)
            if not isinstance(network, dict):
                raise ValueError('network_report.report must return a dict')
            send_stats = network.get('by_sender', {})
            if not isinstance(send_stats, dict) or not all(isinstance(n, dict) for n in send_stats.values()):
                raise ValueError('Expected a by_sender mapping')
            json.dumps(network)
            result['network'] = network
        except Exception as exc:
            network = {}
            result['network_report_error'] = str(exc)
            print(f'Optional network report failed: {exc}', file=sys.stderr)
    else:
        result['network_report_status'] = 'disabled' if args.no_network_report else 'not installed'
    for address, node in network.get('by_sender', {}).items():
        if address in by_address and 'sequence_span' in node:
            for key in ('suspected_tx_failures', 'sniffer_misses', 'unclassified_dsr_gaps'):
                if key in node:
                    by_address[address][key] = node[key]
    (args.output / 'summary.json').write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result, indent=2))
    print(f"Senders ({len(senders)}): {result['sender_ranges'] or '-'}")
    if budget.over_256:
        print(f'Legacy Boot warning: {budget.over_256} frames exceed 256 bytes with FCS. '
              f'Largest observed: {budget.max_bytes} bytes.', file=sys.stderr)
    if network.get('by_sender'):
        print('Network: receipt_matrix.png, links.csv, asymmetry.csv (observed feedback, not RF loss)')
    if peers and not args.no_plots:
        path = args.output / 'loss_top10.png'
        try:
            plot_losses(by_address, path)
            print(f'Plot: {path}')
        except Exception as exc:
            print(f'Optional plot failed: {exc}', file=sys.stderr)
    return 1 if error else 0


if __name__ == '__main__':
    sys.exit(main())
