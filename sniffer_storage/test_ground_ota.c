/* Exercise the actual ACK waiter with a fake clock and USB transport.
 * No test opens a USB device or sends an OTA packet. */
#define _POSIX_C_SOURCE 200809L

#include <time.h>
#if defined(__has_include) && __has_include(<libusb-1.0/libusb.h>)
#include <libusb-1.0/libusb.h>
#else
#include <libusb.h>
#endif

static int fakeClockGettime(clockid_t clockId, struct timespec *value);
static int fakeBulkTransfer(libusb_device_handle *handle, unsigned char endpoint,
                            unsigned char *data, int length, int *transferred,
                            unsigned int timeout);

static int fakeControl(libusb_device_handle *, uint8_t, uint8_t, uint16_t,
                       uint16_t, unsigned char *, uint16_t, unsigned);
#define libusb_control_transfer fakeControl
#define clock_gettime fakeClockGettime
#define libusb_bulk_transfer fakeBulkTransfer
#define main groundOtaProgramMain
#ifndef GROUND_OTA_SOURCE
#define GROUND_OTA_SOURCE "ground_ota.c"
#endif
#include GROUND_OTA_SOURCE
#undef main
#undef libusb_bulk_transfer
#undef clock_gettime
#undef libusb_control_transfer

typedef enum {
    BUSY_THEN_ACK,
    CONTINUOUS_NOISE,
    SILENT_TIMEOUT,
    MALFORMED_THEN_ACK,
    DEVICE_DISCONNECTED,
    COMPLETE_ACK_WITH_TIMEOUT,
    PARTIAL_ACK_WITH_TIMEOUT,
    LEGACY_SYNC, LEGACY_UNSUPPORTED, LEGACY_NO_SYNC, LEGACY_DELAYED,
    LEGACY_BODY, LEGACY_TRUNCATED, LEGACY_SHORT_OUT, LEGACY_ECHO_ONLY,
    CLOCK_FAILURE
} Scenario;

static Scenario scenario;
static uint64_t fakeNowMs;
static uint64_t initialMs;
static unsigned int reads;
static unsigned int invalidReads;
static int failures;
static unsigned int echoes, restored;
static uint8_t marker[RELAY_ECHO_BYTES];

static int fakeControl(libusb_device_handle *h, uint8_t type, uint8_t req, uint16_t value,
                       uint16_t index, unsigned char *p, uint16_t length, unsigned timeout)
{
    (void)h;
    if (!value && timeout && type == 0xc0 && req == 1 && index == 3 && length == 64) {
        memset(p, 0, length);
        if (scenario != LEGACY_UNSUPPORTED) memcpy(p, "UTXD\x01", 5);
        p[12] = 1;
        return 64;
    }
    if (type == 0x41 && req == 1 && !value && index <= 1 && !length) {
        if (!index) ++restored;
        return 0;
    }
    return LIBUSB_ERROR_INVALID_PARAM;
}

static int fakeClockGettime(clockid_t clockId, struct timespec *value)
{
    if (clockId != CLOCK_MONOTONIC || scenario == CLOCK_FAILURE) {
        errno = EINVAL;
        return -1;
    }
    value->tv_sec = (time_t)(fakeNowMs / 1000u);
    value->tv_nsec = (long)((fakeNowMs % 1000u) * 1000000u);
    return 0;
}

static int fakeBulkTransfer(libusb_device_handle *handle, unsigned char endpoint,
                            unsigned char *data, int length, int *transferred,
                            unsigned int timeout)
{
    (void)handle;
    *transferred = 0;
    if (endpoint == CF_USB_EP_OUT) {
        if (length != RELAY_ECHO_BYTES || data[0] != 0xf0 || !timeout) {
            ++invalidReads;
            return LIBUSB_ERROR_INVALID_PARAM;
        }
        if (++echoes == 1) memcpy(marker, data, sizeof(marker));
        *transferred = length - (scenario == LEGACY_SHORT_OUT);
        return LIBUSB_SUCCESS;
    }
    ++reads;
    if (endpoint != CF_USB_EP_IN || length < (int)CF_USB_PACKET_SIZE ||
        timeout == 0u || timeout > 100u || reads > 2000u) {
        ++invalidReads;
        return LIBUSB_ERROR_INVALID_PARAM;
    }

    if (scenario == LEGACY_NO_SYNC || (scenario == LEGACY_DELAYED && !echoes) ||
        (scenario == LEGACY_ECHO_ONLY && reads > 1)) {
        fakeNowMs += timeout;
        return LIBUSB_ERROR_TIMEOUT;
    }
    if (scenario == LEGACY_ECHO_ONLY || (scenario == LEGACY_SYNC && reads == 2u)) {
        memcpy(data, marker, sizeof(marker));
        *transferred = sizeof(marker);
        return LIBUSB_SUCCESS;
    }
    if (scenario == LEGACY_BODY || scenario == LEGACY_TRUNCATED) {
        if (reads == 1) {
            memset(data, 0, 18);
            data[0] = data[1] = 0xbb;
            data[8] = 68;
            *transferred = 18;
            return LIBUSB_SUCCESS;
        }
        if (reads == 2 && scenario == LEGACY_BODY) {
            memset(data, 0, 64);
            *transferred = 64;
            return LIBUSB_SUCCESS;
        }
        /* The final four body bytes equal the ACK; only the next packet counts. */
    }
    if (scenario == SILENT_TIMEOUT ||
        (scenario == COMPLETE_ACK_WITH_TIMEOUT && reads > 1u)) {
        fakeNowMs += timeout;
        return LIBUSB_ERROR_TIMEOUT;
    }

    ++fakeNowMs;
    if (scenario == DEVICE_DISCONNECTED) {
        return LIBUSB_ERROR_NO_DEVICE;
    }
    if (scenario == CONTINUOUS_NOISE ||
        (scenario == BUSY_THEN_ACK && reads <= 40u)) {
        memset(data, 0xBB, 18u);
        *transferred = 18;
        return LIBUSB_SUCCESS;
    }
    if (scenario == MALFORMED_THEN_ACK && reads <= 3u) {
        memcpy(data, localTxAck, SNIFFER_ACK_SIZE);
        if (reads == 1u) {
            *transferred = 3; /* A truncated ACK is not an ACK. */
        } else if (reads == 2u) {
            memset(data + SNIFFER_ACK_SIZE, 0xBB, SNIFFER_ACK_SIZE);
            *transferred = 8; /* An ACK pattern inside payload is not an ACK. */
        } else {
            data[SNIFFER_ACK_SIZE - 1u] ^= 1u;
            *transferred = SNIFFER_ACK_SIZE;
        }
        return LIBUSB_SUCCESS;
    }
    memcpy(data, localTxAck, SNIFFER_ACK_SIZE);
    *transferred = SNIFFER_ACK_SIZE;
    if (scenario == COMPLETE_ACK_WITH_TIMEOUT) {
        return LIBUSB_ERROR_TIMEOUT;
    }
    if (scenario == PARTIAL_ACK_WITH_TIMEOUT && reads == 1u) {
        *transferred = 2;
        return LIBUSB_ERROR_TIMEOUT;
    }
    return LIBUSB_SUCCESS;
}

static void check(const char *name, bool condition)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s (reads=%u, elapsed=%" PRIu64 " ms)\n",
                name, reads, fakeNowMs - initialMs);
        ++failures;
    }
}

static bool runScenario(Scenario nextScenario, unsigned int usbTimeoutMs)
{
    Options options = {0};
    scenario = nextScenario;
    /* A nonzero clock above UINT32_MAX also catches accidental narrowing. */
    fakeNowMs = (uint64_t)UINT32_MAX + 100000u;
    initialMs = fakeNowMs;
    reads = 0u;
    invalidReads = 0u;
    options.endpointIn = CF_USB_EP_IN;
    options.timeoutMs = usbTimeoutMs;
    return waitForLocalTxAck(NULL, &options);
}

static void testLegacy(void)
{
    char *args[] = {"ground_ota", "--legacy-usb", "--device", "2:7", "--no-local-ack"};
    Options o;
    check("legacy needs explicit device", !parseOptions(2, args, &o));
    check("legacy refuses no-ack", !parseOptions(5, args, &o));
    check("explicit legacy selection", parseOptions(4, args, &o) && o.legacyUsb);
    fakeNowMs = initialMs = 49152;
    reads = echoes = restored = invalidReads = 0;
    scenario = LEGACY_UNSUPPORTED;
    check("unknown relay rejected before OUT", !relayLegacySync(NULL, 100) && !echoes);
    scenario = LEGACY_SYNC;
    check("discard stale ACK before matching echo", relayLegacySync(NULL, 100) &&
          reads == 2 && echoes == 1);
    reads = echoes = 0;
    scenario = LEGACY_NO_SYNC;
    check("missing fence restores link", !relayLegacySync(NULL, 100) && restored == 1);
    scenario = LEGACY_DELAYED;
    reads = echoes = 0;
    check("one echo releases delayed ACK", waitForLocalTxAck(NULL, &o) &&
          reads == 2 && echoes == 1);
    scenario = LEGACY_BODY;
    reads = 0;
    check("body tail cannot substitute for ACK", waitForLocalTxAck(NULL, &o) && reads == 4);
    scenario = LEGACY_TRUNCATED;
    reads = 0;
    check("malformed batch aborts", !waitForLocalTxAck(NULL, &o) && reads == 2);
    scenario = LEGACY_ECHO_ONLY;
    reads = echoes = 0;
    initialMs = fakeNowMs;
    check("echo never replaces ACK", !waitForLocalTxAck(NULL, &o) &&
          echoes == 3 && fakeNowMs - initialMs == LOCAL_TX_ACK_TIMEOUT_MS);
    scenario = LEGACY_SHORT_OUT;
    reads = echoes = 0;
    check("short echo fails closed", !relayLegacySync(NULL, 100) && !reads &&
          echoes == 1 && restored == 2 && !invalidReads);
}

/* Structural checks only. End-to-end tests use real signed tickets. */
static void testFleet(void)
{
    char *argv[] = {"ground_ota", "--image-type", "fleet", "--dry-run"};
    Options options;
    check("parse fleet", parseOptions(4, argv, &options) && options.imageType == OTA_IMAGE_FLEET);
    uint8_t file[FLEET_TICKET_BYTES + 224] = {0};
    uint8_t *pkg = file + FLEET_TICKET_BYTES;
    putU32Le(pkg, 0x24080000u);
    putU32Le(pkg + 4, 0x08020009u);
    memcpy(pkg + 144, "DCK1", 4);
    putU32Le(pkg + 148, 0x08020000u);
    putU32Le(pkg + 152, 144u);
    putU32Le(pkg + 156, 42u);
    memset(pkg + 160, 0x55, 64);
    putU32Le(file, 224u);
    putU32Le(file + 4, crc32IsoHdlc(pkg, 224));
    memcpy(file + 8, "DCF1", 4);
    putU32Le(file + 12, 42u);
    file[16] = 2u;
    file[28] = 8u;
    memcpy(file + 32, pkg + 160, 64);
    Image image = {.data = file, .size = 159};
    check("truncated fleet", !unpackFleet(&image));
    image.size = sizeof(file);
    check("unpack fleet", unpackFleet(&image) && image.size == 224);
    check("offline preflight", validTarget(&image, &options));
    const unsigned offsets[] = {0, 4, 8, 12, 16, 29, 32};
    for (size_t i = 0; i < sizeof(offsets) / sizeof(*offsets); ++i) {
        image.ticket[offsets[i]] ^= 1u;
        check("reject malformed ticket", !validTarget(&image, &options));
        image.ticket[offsets[i]] ^= 1u;
    }
    options.dryRun = false;
    options.confirmedRevision = 42;
    check("require explicit relay", !validTarget(&image, &options));
    options.busNumber = 1;
    options.deviceAddress = 2;
    check("ready after relay and revision", validTarget(&image, &options));
    options.confirmedRevision = 43;
    check("reject wrong revision", !validTarget(&image, &options));
    options.confirmedRevision = 42;
    options.assumeYes = true;
    check("reject assumeYes", !validTarget(&image, &options));
    options.assumeYes = false;
    options.waitForLocalAck = false;
    check("require ACK", !validTarget(&image, &options));
    options.waitForLocalAck = true;
    memset(image.ticket + 16, 0, 16);
    check("reject empty recipient set", !validTarget(&image, &options));
    memset(image.ticket + 17, 0xff, 6);
    image.ticket[16] = 6u;
    check("allow 50 addresses", validTarget(&image, &options));
    image.ticket[16] |= 8u;
    check("reject 51 addresses", !validTarget(&image, &options));
    image.ticket[16] = 6u;
    options.allDevices = true;
    check("reject --all on signed list", !validTarget(&image, &options));
    memcpy(image.ticket + 8, "DCA1", 4);
    check("reject all-fleet ticket with any recipients", !validTarget(&image, &options));
    memset(image.ticket + 16, 0, 16);
    check("allow explicit --all on DCA1", validTarget(&image, &options));
    options.allDevices = false;
    check("reject DCA1 live without --all", !validTarget(&image, &options));
    options.dryRun = true;
    check("allow offline DCA1 without --all", validTarget(&image, &options));
    memcpy(image.ticket + 8, "DCX1", 4);
    check("reject unknown deployment scope", !validTarget(&image, &options));
    char *allArgs[] = {"ground_ota", "--image-type", "fleet", "--all"};
    check("parse explicit --all", parseOptions(4, allArgs, &options) && options.allDevices);
    options.imageType = OTA_IMAGE_BOOTLOADER;
    options.dryRun = true;
    check("reject --all on local Stage 1", !validTarget(&image, &options));
}

int main(void)
{
    testFleet();
    testLegacy();
    bool result = runScenario(BUSY_THEN_ACK, USB_TRANSFER_TIMEOUT_MS);
    check("ACK after 40 immediate Sniffer packets is accepted", result);
    check("busy stream does not consume a fictional 100 ms per read",
          reads == 41u && fakeNowMs - initialMs == 41u && invalidReads == 0u);

    result = runScenario(CONTINUOUS_NOISE, USB_TRANSFER_TIMEOUT_MS);
    check("continuous non-ACK traffic still expires", !result);
    check("continuous traffic uses the real 1500 ms deadline",
          fakeNowMs - initialMs == LOCAL_TX_ACK_TIMEOUT_MS && invalidReads == 0u);

    result = runScenario(SILENT_TIMEOUT, 73u);
    check("silent receiver expires", !result);
    check("last poll is clipped to the remaining deadline",
          reads == 21u && fakeNowMs - initialMs == LOCAL_TX_ACK_TIMEOUT_MS &&
          invalidReads == 0u);

    result = runScenario(MALFORMED_THEN_ACK, USB_TRANSFER_TIMEOUT_MS);
    check("only the standalone exact four-byte ACK is accepted",
          result && reads == 4u && invalidReads == 0u);

    result = runScenario(DEVICE_DISCONNECTED, USB_TRANSFER_TIMEOUT_MS);
    check("transport errors fail immediately", !result && reads == 1u);

    result = runScenario(COMPLETE_ACK_WITH_TIMEOUT, USB_TRANSFER_TIMEOUT_MS);
    check("transferred ACK bytes remain valid with a timeout status",
          result && reads == 1u);

    result = runScenario(PARTIAL_ACK_WITH_TIMEOUT, USB_TRANSFER_TIMEOUT_MS);
    check("timeout with partial ACK keeps waiting for a complete ACK",
          result && reads == 2u);

    result = runScenario(CLOCK_FAILURE, USB_TRANSFER_TIMEOUT_MS);
    check("clock failure returns without polling USB", !result && reads == 0u);

    if (failures) {
        fprintf(stderr, "%d ground_ota test(s) failed\n", failures);
        return EXIT_FAILURE;
    }
    puts("ground_ota ACK, legacy USB and fleet tests passed (mock clock and USB, no hardware access)");
    return EXIT_SUCCESS;
}
