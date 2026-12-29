#ifndef RELAY_CONTROL_H
#define RELAY_CONTROL_H

#include <inttypes.h>
#ifdef _WIN32
#include <windows.h>
#else
#include <time.h>
#endif

static const uint8_t localTxAck[SNIFFER_ACK_SIZE] = {
    0xACu, 0xC0u, 0x00u, 0x01u
};

static bool monotonicMilliseconds(uint64_t *milliseconds)
{
#ifdef _WIN32
    *milliseconds = (uint64_t)GetTickCount64();
#else
    struct timespec now;

    if (clock_gettime(CLOCK_MONOTONIC, &now) != 0) {
        fprintf(stderr, "Could not read monotonic clock: %s\n", strerror(errno));
        return false;
    }
    *milliseconds = (uint64_t)now.tv_sec * 1000u +
                    (uint64_t)now.tv_nsec / 1000000u;
#endif
    return true;
}

/* The older UTXD bridge speaks CRTP link echo (port 15, channel 0).
 * A 13-byte echo is neither an 18/20-byte UWB header nor a TX ACK.
 * Only use it at record boundaries, never after an incomplete OUT. */
#define RELAY_ECHO_BYTES 13u

static bool relayEcho(libusb_device_handle *handle, uint8_t *marker, unsigned timeout)
{
    int n = 0;
    int rc = libusb_bulk_transfer(handle, CF_USB_EP_OUT, marker, RELAY_ECHO_BYTES, &n, timeout);
    if (rc != LIBUSB_SUCCESS || n != (int)RELAY_ECHO_BYTES) {
        fprintf(stderr, "USB link echo failed (%d, %d bytes)\n", rc, n);
        return false;
    }
    return true;
}

/* The legacy bridge queues each BBBB header and its body as an atomic batch.
 * A four-byte final fragment can have the exact bit pattern of a TX ACK. */
static int relayCaptureFragment(const uint8_t *p, int n, unsigned *left)
{
    if (n <= 0) return false;
    if (*left) {
        unsigned expected = *left > CF_USB_PACKET_SIZE ? CF_USB_PACKET_SIZE : *left;
        if ((unsigned)n != expected) return -1;
        *left -= expected;
        return true;
    }
    if (n != 18 || memcmp(p, "\xbb\xbb\x00\x00", 4) != 0) return false;
    *left = p[8] | ((unsigned)p[9] << 8);
    return true;
}

/* A fresh echo establishes a boundary before the first UWB command.
 * Later echoes only advance a delayed IN transfer. They never satisfy an ACK. */
static bool relayWaitReply(libusb_device_handle *handle, unsigned char endpoint,
                           unsigned int usbTimeout, unsigned int ackTimeout,
                           bool verbose, bool legacy, const uint8_t *fence)
{
    uint8_t received[CF_USB_PACKET_SIZE];
    uint64_t started, now;
    uint64_t receivedPackets = 0u, receivedBytes = 0u;
    unsigned left = 0, pokes = 0;
    const unsigned pokeAt[] = {6u, 40u, 200u};
    const char *what = fence ? "USB link echo" : "relay UWB TX completion ACK";

    if (!monotonicMilliseconds(&started)) {
        return false;
    }
    for (;;) {
        int transferred = 0;
        unsigned int remaining;
        unsigned int timeout = usbTimeout < 100u ? usbTimeout : 100u;
        int result;

        if (!monotonicMilliseconds(&now)) {
            return false;
        }
        if (now - started >= ackTimeout) {
            break;
        }
        remaining = ackTimeout - (unsigned int)(now - started);
        if (timeout > remaining) {
            timeout = remaining;
        }
        if (legacy && pokes < sizeof(pokeAt) / sizeof(pokeAt[0])) {
            unsigned elapsed = (unsigned)(now - started);
            if (elapsed >= pokeAt[pokes]) {
                uint8_t marker[RELAY_ECHO_BYTES] = {0xf0, 'p', 'o', 'l', 'l'};
                marker[5] = (uint8_t)++pokes;
                if (!relayEcho(handle, marker, timeout)) return false;
                continue;
            }
            if (timeout > pokeAt[pokes] - elapsed) timeout = pokeAt[pokes] - elapsed;
        }
        result = libusb_bulk_transfer(handle, endpoint, received,
                                      sizeof(received), &transferred,
                                      timeout);

        if (result != LIBUSB_SUCCESS && result != LIBUSB_ERROR_TIMEOUT) {
            fprintf(stderr,
                    "Local TX ACK Bulk IN endpoint 0x%02X failed: %s (%d)\n",
                    endpoint, libusb_error_name(result), result);
            return false;
        }

        /* Sniffer traffic shares Bulk IN and may complete immediately. Only
         * real elapsed time consumes the ACK deadline, not the requested
         * timeout. libusb can also return transferred bytes on a timeout. */
        if (transferred > 0) {
            ++receivedPackets;
            receivedBytes += (unsigned int)transferred;
        }
        if (verbose && transferred > 0) {
            fprintf(stderr, "USB RX (%d):", transferred);
            for (int i = 0; i < transferred; ++i) fprintf(stderr, " %02X", received[i]);
            fputc('\n', stderr);
        }

        if (legacy) {
            int fragment = relayCaptureFragment(received, transferred, &left);
            if (fragment < 0) {
                fprintf(stderr, "Truncated legacy capture batch. Cannot identify %s.\n", what);
                return false;
            }
            if (fragment > 0) continue;
        }
        if (fence) {
            if (transferred == (int)RELAY_ECHO_BYTES &&
                memcmp(received, fence, RELAY_ECHO_BYTES) == 0) return true;
            continue;
        }
        if (transferred == (int)SNIFFER_ACK_SIZE &&
            memcmp(received, localTxAck, SNIFFER_ACK_SIZE) == 0) {
            return true;
        }
    }

    fprintf(stderr,
            "Timed out waiting for %s "
            "(elapsed=%" PRIu64 " ms, USB IN packets=%" PRIu64
            ", bytes=%" PRIu64 ")\n",
            what, now - started, receivedPackets, receivedBytes);
    return false;
}

static void relayRestoreLink(libusb_device_handle *handle, unsigned timeout)
{
    if (libusb_control_transfer(handle, 0x41, 1, 0, 0, NULL, 0, timeout) != 0)
        fprintf(stderr, "Warning: could not restore the relay CRTP link.\n");
}

static bool relayLegacySync(libusb_device_handle *handle, unsigned timeout)
{
    uint8_t page[64];
    uint8_t fence[RELAY_ECHO_BYTES] = {0xf0, 's', 'y', 'n', 'c'};
    uint64_t stamp;
    /* Opt-in only. Do not probe arbitrary USB devices or SNF2 by default. */
    int rc = libusb_control_transfer(handle, 0xc0, 1, 0, 3, page, sizeof(page), timeout);
    if (rc != 64 || memcmp(page, "UTXD\x01\x00\x00\x00", 8) || !(page[12] & 1u)) {
        fprintf(stderr, "Expected a ready UTXD v1 relay. No UWB command sent.\n");
        return false;
    }
    if (!monotonicMilliseconds(&stamp)) return false;
    memcpy(fence + 5, &stamp, sizeof(stamp));
    if (libusb_control_transfer(handle, 0x41, 1, 0, 1, NULL, 0, timeout) != 0 ||
        !relayEcho(handle, fence, timeout) ||
        !relayWaitReply(handle, CF_USB_EP_IN, timeout, 1500, false, true, fence)) {
        relayRestoreLink(handle, timeout);
        fprintf(stderr, "USB synchronization failed. Check relay power and session before retrying.\n");
        return false;
    }
    fprintf(stderr, "UTXD v1 USB echo synchronized. Still requiring an exact local TX ACK.\n");
    return true;
}

/* The capture protocol and the local TX ack share endpoint 0x81. Claim
 * interface 0 first. Stop the raw stream, then drain only the old USB IN
 * traffic. Never issue an RF command here or treat a buffered ack as fresh. */
static bool relayPrepareControl(libusb_device_handle *handle, uint8_t endpoint,
                                unsigned int timeoutMs, bool legacy)
{
    int rc = libusb_control_transfer(handle, 0x41, 0x53, 0, 0, NULL, 0, timeoutMs);
    if (rc != 0) {
        fprintf(stderr, "Could not leave SNF2 capture (%d). Close the logger and check the relay firmware.\n", rc);
        return false;
    }
    for (unsigned i = 0; i < 64U; ++i) {
        uint8_t packet[CF_USB_PACKET_SIZE];
        int n = 0;
        rc = libusb_bulk_transfer(handle, endpoint, packet, sizeof(packet), &n, 10);
        if (rc == LIBUSB_ERROR_TIMEOUT && n == 0)
            return !legacy || relayLegacySync(handle, timeoutMs);
        if (rc != 0 && rc != LIBUSB_ERROR_TIMEOUT) {
            fprintf(stderr, "Failed to drain stale USB IN data (%d)\n", rc);
            return false;
        }
    }
    fprintf(stderr, "USB IN is still busy. Stop capture before sending.\n");
    return false;
}
#endif
