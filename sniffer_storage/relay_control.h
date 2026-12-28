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

static bool relayWaitAck(libusb_device_handle *handle, unsigned char endpoint,
                         unsigned int usbTimeout, unsigned int ackTimeout, bool verbose)
{
    uint8_t received[CF_USB_PACKET_SIZE];
    uint64_t started, now;
    uint64_t receivedPackets = 0u, receivedBytes = 0u;
    const unsigned int pollTimeout = 100u;

    if (!monotonicMilliseconds(&started)) {
        return false;
    }
    for (;;) {
        int transferred = 0;
        unsigned int remaining;
        unsigned int timeout = usbTimeout < pollTimeout
                                   ? usbTimeout : pollTimeout;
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

        if (transferred == (int)SNIFFER_ACK_SIZE &&
            memcmp(received, localTxAck, SNIFFER_ACK_SIZE) == 0) {
            return true;
        }
    }

    fprintf(stderr,
            "Timed out waiting for relay UWB TX completion ACK "
            "(elapsed=%" PRIu64 " ms, USB IN packets=%" PRIu64
            ", bytes=%" PRIu64 ")\n",
            now - started, receivedPackets, receivedBytes);
    return false;
}

/* The capture protocol and the local TX ack share endpoint 0x81. Claim
 * interface 0 first. Stop the raw stream, then drain only the old USB IN
 * traffic. Never issue an RF command here or treat a buffered ack as fresh. */
static bool relayPrepareControl(libusb_device_handle *handle, uint8_t endpoint,
                                unsigned int timeoutMs)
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
        if (rc == LIBUSB_ERROR_TIMEOUT && n == 0) return true;
        if (rc != 0 && rc != LIBUSB_ERROR_TIMEOUT) {
            fprintf(stderr, "Failed to drain stale USB IN data (%d)\n", rc);
            return false;
        }
    }
    fprintf(stderr, "USB IN is still busy. Stop capture before sending.\n");
    return false;
}
#endif
