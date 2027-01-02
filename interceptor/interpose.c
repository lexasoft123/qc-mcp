// DYLD interposer / bridge for Cortex Control <-> Quad Cortex USB-HID.
//
// It hooks the app's HID calls so an external MCP can share the app's (exclusive)
// device session — letting Cortex Control and the MCP run at the SAME time:
//
//   host -> QC : IOHIDDeviceSetReport               (also injectable via QC_INJECT fifo)
//   QC -> host : IOHIDDeviceRegisterInputReportCallback (mirrored to the QC_OUT fifo)
//
// FIFOs (created on load):
//   QC_INJECT (default /tmp/qc_inject) : MCP writes 129-byte HID reports -> sent to QC
//   QC_INJECT.v2 : source byte ('P' Patchbay, 'M' MCP, '?' unknown) + 129-byte report
//   QC_OUT    (default /tmp/qc_in)     : every device->host report, length-prefixed,
//                                        forwarded to the MCP  [uint16 LE len][report]
// The app is unaffected when no MCP is attached (the OUT fifo has no reader, so
// forwarding is skipped). Set QC_VERBOSE=1 to also log every frame to QC_LOG.
//
// Build (see build.sh) and inject via DYLD_INSERT_LIBRARIES into a re-signed copy
// of Cortex Control.
#include <CoreFoundation/CoreFoundation.h>
#include <IOKit/hid/IOHIDDevice.h>
#include <stdio.h>
#include <stdarg.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <errno.h>
#include <pthread.h>
#include <mach/mach_time.h>
#include <fcntl.h>
#include <unistd.h>
#include <sys/stat.h>
#include <signal.h>
#include <limits.h>

static FILE *g_log = NULL;
static int g_verbose = 0;
static pthread_mutex_t g_mu = PTHREAD_MUTEX_INITIALIZER;
static mach_timebase_info_data_t g_tb;
static double now_ms(void);

#define LOG_LIMIT (8 * 1024 * 1024)
static char g_log_path[PATH_MAX], g_backup[PATH_MAX];

static FILE *open_log(void) {
    int fd = open(g_log_path, O_RDWR | O_APPEND | O_CREAT | O_NOFOLLOW, 0600);
    if (fd < 0) return NULL;
    FILE *file = fdopen(fd, "a+");
    if (!file) close(fd);
    return file;
}

// Archive both pieces of the last session in one file. Read only the tail
// of oversized logs left by older builds, and never split a line at the cut.
static int append_tail(int out, int fd, off_t size) {
    size_t count = size > LOG_LIMIT ? LOG_LIMIT : (size_t)size;
    if (!count) return 1;
    char *tail = malloc(count);
    if (!tail) return 0;
    int ok = 0;
    if (pread(fd, tail, count, size - count) == (ssize_t)count) {
        char *end = size > LOG_LIMIT ? memchr(tail, '\n', count) : NULL;
        size_t skip = end ? (size_t)(end + 1 - tail) : 0;
        ok = write(out, tail + skip, count - skip) == (ssize_t)(count - skip);
    }
    free(tail);
    return ok;
}

// Keep includes the session we're about to start. Only touch our numbered
// archives, newest first on disk, oldest first when making room.
static int start_session(int fd, int keep) {
    struct stat st, part;
    if (fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_nlink != 1) return 0;
    // Older builds created the active log with the process umask.
    if ((st.st_mode & 0077) && fchmod(fd, 0600)) return 0;
    int split = lstat(g_backup, &part) == 0;
    if (split && !S_ISREG(part.st_mode)) return 0;
    int previous = st.st_size > 0 || split;
    char src[PATH_MAX], dst[PATH_MAX];
    for (int i = 9; i >= 1; --i) {
        snprintf(src, sizeof(src), "%s.session-%d", g_log_path, i);
        if (i >= keep || (previous && i == keep - 1)) {
            if (unlink(src) && errno != ENOENT) return 0;
        } else if (previous) {
            snprintf(dst, sizeof(dst), "%s.session-%d", g_log_path, i + 1);
            if (rename(src, dst) && errno != ENOENT) return 0;
        }
    }
    if (!previous) return 1;
    if (keep > 1) {
        int out = open(src, O_CREAT | O_EXCL | O_WRONLY, 0600);
        if (out < 0) return 0;
        int ok = 1;
        if (split) {
            int old = open(g_backup, O_RDONLY | O_NOFOLLOW);
            ok = old >= 0 && append_tail(out, old, part.st_size);
            if (old >= 0) close(old);
        }
        ok = ok && append_tail(out, fd, st.st_size);
        if (close(out) || !ok) { unlink(src); return 0; }
    }
    if (split && unlink(g_backup)) return 0;
    return ftruncate(fd, 0) == 0;
}

static void log_line(const uint8_t *bytes, long len, const char *fmt, ...) {
    char line[2304];  // 1024-byte callback snapshot as hex, plus header
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(line, sizeof(line), fmt, ap);
    va_end(ap);
    if (n < 0 || len < 0 || len > 1024 || (size_t)n + 2 * len >= sizeof(line)) return;
    const char hex[] = "0123456789abcdef";
    for (long i = 0; i < len; ++i) {
        line[n++] = hex[bytes[i] >> 4];
        line[n++] = hex[bytes[i] & 15];
    }
    line[n++] = '\n';

    // Input, app writes and injected writes share one stream and rollover.
    pthread_mutex_lock(&g_mu);
    struct stat st;
    if (g_log && fstat(fileno(g_log), &st) == 0) {
        if (S_ISREG(st.st_mode) && st.st_size + n > LOG_LIMIT) {
            if (rename(g_log_path, g_backup)) goto done;
            fclose(g_log);
            g_log = open_log();
        }
        if (g_log) {
            fwrite(line, 1, n, g_log);
            fflush(g_log);
        }
    }
done:
    pthread_mutex_unlock(&g_mu);
}

// Version READ is a session operation, not a harmless identity query: it rotates
// comms_version and breaks Cortex Control's encrypted cloud channel. Publish
// only sanitized metadata observed from the APP's handshake, over local IPC.
#define IDENTITY_MAX 4096
static pthread_mutex_t g_identity_mu = PTHREAD_MUTEX_INITIALIZER;
static uint8_t g_identity[IDENTITY_MAX];
static size_t g_identity_length = 0;
static unsigned long g_identity_generation = 0, g_identity_written = 0;
static IOHIDDeviceRef g_identity_device = NULL;
static uint64_t g_app_meters = 0;
static const char *out_path(void);

// Serialize both writers and teardown. Never hold the identity or mirror
// locks across a device write, since input callbacks also need them.
static pthread_mutex_t g_tx_mu = PTHREAD_MUTEX_INITIALIZER;
static IOHIDDeviceRef g_tx_device;
static int g_at_boundary;
static void iq_clear(void);

static int identity_path(char *path, size_t capacity) {
    int n = snprintf(path, capacity, "%s.identity", out_path());
    return n > 0 && (size_t)n < capacity;
}

static void identity_clear(IOHIDDeviceRef device) {
    char path[PATH_MAX];
    IOHIDDeviceRef release = NULL;
    pthread_mutex_lock(&g_tx_mu);
    pthread_mutex_lock(&g_identity_mu);
    if (!device || device == g_identity_device) {
        release = g_tx_device;
        g_tx_device = NULL;
        g_at_boundary = 0;
        iq_clear();
        g_app_meters = 0;
        g_identity_length = 0;
        g_identity_device = NULL;
        g_identity_generation++;
        if (identity_path(path, sizeof(path))) unlink(path);
    }
    pthread_mutex_unlock(&g_identity_mu);
    pthread_mutex_unlock(&g_tx_mu);
    if (release) CFRelease(release);
}

static int pb_varint(const uint8_t *bytes, size_t length, size_t *offset, uint64_t *value) {
    *value = 0;
    for (unsigned shift = 0; shift < 70 && *offset < length; shift += 7) {
        uint8_t byte = bytes[(*offset)++];
        if (shift == 63 && byte > 1) return 0;
        *value |= (uint64_t)(byte & 127) << shift;
        if (!(byte & 128)) return 1;
    }
    return 0;
}

// GridModelMeter (37) has no owner ID. An editor opened mid-sample must
// keep its subscription when MCP releases the same cell. Never filter app I/O.
static int meter_cleanup_conflicts(IOHIDDeviceRef device, const uint8_t *report,
                                   size_t size, int from_app) {
    if (size < 11 || report[0] != 2 || report[2] != 0xc0 ||
        report[1] < 8 || report[1] > size - 3) return 0;
    const uint8_t *body = report + 3;
    size_t length = report[1] - 8, offset = 0;
    if (body[length] != 37 || body[length + 1] != 0) return 0;
    uint64_t fields[5] = {0};
    while (offset < length) {
        uint64_t tag;
        if (!pb_varint(body, length, &offset, &tag) || (tag & 7) || tag < 8 || tag > 32 ||
            !pb_varint(body, length, &offset, &fields[tag >> 3])) return 0;
    }
    uint64_t action = fields[1], row = fields[3], col = fields[4];
    if (action != 0 && action != 2) return 0;
    uint64_t target;
    if (row == UINT64_MAX && col == UINT64_MAX) target = UINT64_C(1) << 36;
    else if (row < 4 && col == UINT64_MAX) target = UINT64_C(1) << (32 + row);
    else if (row < 4 && col < 8) target = UINT64_C(1) << (8 * row + col);
    else return 0;

    int conflict = 0;
    pthread_mutex_lock(&g_identity_mu);
    if (device == g_identity_device) {
        if (from_app) {
            if (action == 0) g_app_meters |= target;
            else if (row == UINT64_MAX) g_app_meters = 0;
            else g_app_meters &= ~target;
        } else if (action == 2) {
            conflict = (g_app_meters & target) != 0 || (row == UINT64_MAX && g_app_meters);
        }
    }
    pthread_mutex_unlock(&g_identity_mu);
    return conflict;
}

static void identity_record(IOHIDDeviceRef device, const uint8_t *bytes, size_t length) {
    uint8_t metadata[IDENTITY_MAX];
    size_t offset = 0, output = 0;
    int has_firmware = 0;
    if (length > sizeof(metadata)) return;
    while (offset < length) {
        size_t start = offset;
        uint64_t tag, value;
        if (!pb_varint(bytes, length, &offset, &tag) || !(tag >> 3)) return;
        unsigned field = (unsigned)(tag >> 3), wire = tag & 7;
        if (wire == 0) {
            if (!pb_varint(bytes, length, &offset, &value)) return;
        } else if (wire == 2) {
            if (!pb_varint(bytes, length, &offset, &value) || value > length - offset) return;
            if (field == 4 && value) has_firmware = 1;  // zenos_git_hash
            offset += (size_t)value;
        } else if (wire == 1 || wire == 5) {
            size_t size = wire == 1 ? 8 : 4;
            if (size > length - offset) return;
            offset += size;
        } else return;
        if (field != 10) {  // never persist opaque comms/session material
            memcpy(metadata + output, bytes + start, offset - start);
            output += offset - start;
        }
    }
    if (!has_firmware) return;  // ignore Version ACKs, not complete identity
    pthread_mutex_lock(&g_identity_mu);
    if (g_identity_device != device) {
        pthread_mutex_unlock(&g_identity_mu);
        return;  // a late callback from a closed/unregistered device
    }
    memcpy(g_identity, metadata, output);
    g_identity_length = output;
    g_identity_device = device;
    g_identity_generation++;
    pthread_mutex_unlock(&g_identity_mu);
}

// Called by the background FIFO thread, never by a HID callback. Atomic rename
// prevents readers seeing a partial update; generation check prevents publishing
// an old device's metadata after close/unregister invalidated it.
static void identity_publish(void) {
    uint8_t metadata[IDENTITY_MAX];
    size_t length;
    unsigned long generation;
    char path[PATH_MAX], temporary[PATH_MAX];
    pthread_mutex_lock(&g_identity_mu);
    length = g_identity_length;
    generation = g_identity_generation;
    if (!length || generation == g_identity_written) {
        pthread_mutex_unlock(&g_identity_mu);
        return;
    }
    memcpy(metadata, g_identity, length);
    pthread_mutex_unlock(&g_identity_mu);
    if (!identity_path(path, sizeof(path))) return;
    int n = snprintf(temporary, sizeof(temporary), "%s.tmp.%ld", path, (long)getpid());
    if (n < 0 || (size_t)n >= sizeof(temporary)) return;
    int fd = open(temporary, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW, 0600);
    if (fd < 0) return;
    struct stat st;
    if (fstat(fd, &st) || st.st_uid != geteuid() || !S_ISREG(st.st_mode) || fchmod(fd, 0600)) {
        close(fd); return;
    }
    FILE *file = fdopen(fd, "wb");
    if (!file) { close(fd); unlink(temporary); return; }
    int ok = fprintf(file, "QC_IDENTITY_V1 %ld\n", (long)getpid()) > 0;
    ok = (fwrite(metadata, 1, length, file) == length) && ok;
    if (fclose(file)) ok = 0;
    pthread_mutex_lock(&g_identity_mu);
    if (ok && generation == g_identity_generation && g_identity_length && !rename(temporary, path))
        g_identity_written = generation;
    else unlink(temporary);
    pthread_mutex_unlock(&g_identity_mu);
}


// Queue operations run under g_tx_mu. An idle app remains at a message
// boundary until its next FIRST, so we needn't wait for its next heartbeat.
#define IQ_CAP 128
static struct { uint8_t frame[129]; char source; } g_iq[IQ_CAP];
// head..tail contains only COMPLETE messages. A producer stages a new message
// beyond tail and publishes it atomically on LAST. Otherwise the app can drain
// FIRST, send one of its own messages, then drain the remaining MCP chunks.
static int g_iq_head = 0, g_iq_tail = 0;
static int g_iq_pending_tail = 0, g_iq_pending_source = 0, g_iq_dropping = 0;

static void iq_clear(void) {
    g_iq_head = g_iq_tail = g_iq_pending_tail = 0;
    g_iq_pending_source = g_iq_dropping = 0;
}

static const char *source_name(char source) {
    return source == 'P' ? "Patchbay" : source == 'M' ? "MCP" : "Bridge";
}

static void iq_push(const uint8_t *frame, char source) {
    int first = frame[2] & 0x40, last = frame[2] & 0x80;
    if (first) {
        // A new FIRST also abandons any interrupted writer's partial message.
        g_iq_pending_tail = g_iq_tail;
        g_iq_pending_source = source;
        g_iq_dropping = 0;
    }
    if (!g_iq_pending_source || g_iq_pending_source != source) return;  // never splice two writers
    if (!g_iq_dropping) {
        int nxt = (g_iq_pending_tail + 1) % IQ_CAP;
        if (nxt == g_iq_head) {
            // Roll back the entire pending message; committed messages survive.
            g_iq_dropping = 1;
            g_iq_pending_tail = g_iq_tail;
            log_line(NULL, 0, "%.3f %s dropped whole message: queue full", now_ms(), source_name(source));
        } else {
            memcpy(g_iq[g_iq_pending_tail].frame, frame, 129);
            g_iq[g_iq_pending_tail].source = source;
            g_iq_pending_tail = nxt;
        }
    }
    if (last) {
        if (!g_iq_dropping) g_iq_tail = g_iq_pending_tail;
        g_iq_pending_source = 0;
    }
}

// Keep the writer lock through the LAST of every injected message.
static void iq_flush(IOHIDDeviceRef device) {
    while (g_iq_head != g_iq_tail) {
        const uint8_t *frame = g_iq[g_iq_head].frame;
        char source = g_iq[g_iq_head].source;
        g_iq_head = (g_iq_head + 1) % IQ_CAP;
        if (meter_cleanup_conflicts(device, frame, 129, 0)) continue;
        IOReturn r = IOHIDDeviceSetReport(device, 1 /*Output*/, frame[0], frame, 129);
        if (g_verbose)
            log_line(frame, 129, "%.3f INJECT source=%s id=%u len=129 ret=0x%08x ",
                     now_ms(), source_name(source), frame[0], r);
    }
}

// device->host mirror to the MCP.
static int g_out_fd = -1;
static pthread_mutex_t g_out_mu = PTHREAD_MUTEX_INITIALIZER;
static unsigned long g_out_dropped;
static int g_out_resync;

static void iq_receive(const uint8_t *frame, char source) {
    pthread_mutex_lock(&g_tx_mu);
    if (g_tx_device) {
        iq_push(frame, source);
        if (g_at_boundary && g_iq_head != g_iq_tail) {
            // The forwarder can take 200 ms to connect on first attach.
            // Keep the normal app-boundary flush until replies can be mirrored.
            pthread_mutex_lock(&g_out_mu);
            int ready = g_out_fd >= 0;
            pthread_mutex_unlock(&g_out_mu);
            if (ready) iq_flush(g_tx_device);
        }
    }
    pthread_mutex_unlock(&g_tx_mu);
}

static void *inject_thread(void *arg);
static void *out_thread(void *arg);
static double now_ms(void);

#ifndef QC_INTERPOSE_TEST
__attribute__((constructor))
#endif
static void init_log(void) {
    // Never let a broken FIFO write (MCP disconnected) kill the host app.
    signal(SIGPIPE, SIG_IGN);
    identity_clear(NULL);
    const char *p = getenv("QC_LOG");
    if (!p) p = "/tmp/qc_hid_log.txt";
    const char *verbose = getenv("QC_VERBOSE");
    g_verbose = verbose && strcmp(verbose, "0") != 0;
    mach_timebase_info(&g_tb);
    if ((!verbose || g_verbose) && strlen(p) + sizeof(".session-9") <= PATH_MAX) {
        strlcpy(g_log_path, p, sizeof(g_log_path));
        snprintf(g_backup, sizeof(g_backup), "%s.1", p);
        const char *sessions = getenv("QC_LOG_SESSIONS");
        long keep = sessions ? strtol(sessions, NULL, 10) : 3;
        g_log = open_log();
        if (g_log && !start_session(fileno(g_log), keep >= 1 && keep <= 10 ? (int)keep : 3)) {
            fclose(g_log);
            g_log = NULL;
        }
        log_line(NULL, 0, "===== interpose loaded pid=%d =====", getpid());
    }
    pthread_t t1, t2, tagged;
    if (!pthread_create(&tagged, NULL, inject_thread, (void *)"v2")) pthread_detach(tagged);
    pthread_create(&t1, NULL, inject_thread, NULL);
    pthread_detach(t1);
    pthread_create(&t2, NULL, out_thread, NULL);
    pthread_detach(t2);
}

static double now_ms(void) {
    uint64_t t = mach_absolute_time();
    return (double)t * g_tb.numer / g_tb.denom / 1e6;
}

// Keep legacy writers on their own FIFO. Only the original 129 bytes reach USB.
static void *inject_thread(void *arg) {
    const char *path = getenv("QC_INJECT");
    if (!path) path = "/tmp/qc_inject";
    char tagged[PATH_MAX];
    if (arg) {
        if ((size_t)snprintf(tagged, sizeof(tagged), "%s.v2", path) >= sizeof(tagged)) return NULL;
        path = tagged;
    }
    if (mkfifo(path, 0600) && errno != EEXIST) return NULL;
    struct stat st;
    if (lstat(path, &st) || !S_ISFIFO(st.st_mode) || st.st_uid != geteuid()) return NULL;
    uint8_t buf[130];
    size_t size = arg ? 130 : 129;
    for (;;) {
        int fd = open(path, O_RDONLY | O_NOFOLLOW);  // blocks until a writer opens
        if (fd < 0) { sleep(1); continue; }
        for (;;) {
            size_t got = 0;
            int eof = 0;
            while (got < size) {
                ssize_t n = read(fd, buf + got, size - got);
                if (n <= 0) { eof = 1; break; }
                got += (size_t)n;
            }
            if (got == size && (!arg || buf[0] == 'M' || buf[0] == 'P' || buf[0] == '?'))
                iq_receive(arg ? buf + 1 : buf, arg ? buf[0] : '?');
            if (eof) break;         // writer closed; reopen and wait for next
        }
        close(fd);
    }
    return NULL;
}

// ---- device->host mirror: keep the OUT fifo open for writing when the MCP is
//      listening (non-blocking, so the app is never stalled if no MCP is there) ----
static const char *out_path(void) {
    const char *p = getenv("QC_OUT");
    return p ? p : "/tmp/qc_in";
}

static void *out_thread(void *arg) {
    const char *path = out_path();
    mkfifo(path, 0666);
    for (;;) {
        identity_publish();
        pthread_mutex_lock(&g_out_mu);
        int disconnected = g_out_fd < 0;
        unsigned long dropped = g_out_dropped;
        g_out_dropped = 0;
        pthread_mutex_unlock(&g_out_mu);
        if (dropped)
            log_line(NULL, 0, "%.3f MIRROR dropped %lu reports, waiting for a message start",
                     now_ms(), dropped);
        if (disconnected) {
            int fd = open(path, O_WRONLY | O_NONBLOCK);  // ENXIO until MCP reads
            if (fd >= 0) {
                pthread_mutex_lock(&g_out_mu);
                g_out_fd = fd;
                g_out_resync = 1;
                pthread_mutex_unlock(&g_out_mu);
            }
        }
        usleep(200000);
    }
    return NULL;
}

// forward one device->host report to the MCP as [uint16 LE len][report].
static void forward_report(const uint8_t *report, long len) {
    if (len < 3 || len > 1024) return;
    uint8_t frame[2 + 1024];
    frame[0] = (uint8_t)(len & 0xff);
    frame[1] = (uint8_t)((len >> 8) & 0xff);
    memcpy(frame + 2, report, (size_t)len);
    pthread_mutex_lock(&g_out_mu);
    if (g_out_fd >= 0 && (!g_out_resync || (report[2] & 0x40))) {
        // Never block the app. A lost fragment invalidates the rest of the message.
        ssize_t n;
        do {
            n = write(g_out_fd, frame, (size_t)len + 2);
        } while (n < 0 && errno == EINTR);
        g_out_resync = n != len + 2;
        if (n < 0 && (errno == EPIPE || errno == EBADF)) {
            close(g_out_fd);
            g_out_fd = -1;   // reader went away; out_thread reopens
        } else if (g_out_resync) {
            g_out_dropped++;
        }
    }
    pthread_mutex_unlock(&g_out_mu);
}

// ---- device open (log options) ----
static IOReturn my_DeviceOpen(IOHIDDeviceRef device, IOOptionBits options) {
    IOReturn r = IOHIDDeviceOpen(device, options);
    if (r == kIOReturnSuccess) {
        identity_clear(NULL);
        pthread_mutex_lock(&g_identity_mu);
        g_identity_device = device;
        pthread_mutex_unlock(&g_identity_mu);
    }
    log_line(NULL, 0, "%.3f OPEN device=%p options=0x%x -> 0x%08x",
             now_ms(), (void *)device, options, r);
    return r;
}

static IOReturn my_DeviceClose(IOHIDDeviceRef device, IOOptionBits options) {
    identity_clear(device);
    return IOHIDDeviceClose(device, options);
}

// ---- host -> device ----
static IOReturn my_SetReport(IOHIDDeviceRef device, IOHIDReportType type,
                             CFIndex reportID, const uint8_t *report,
                             CFIndex reportLength) {
    pthread_mutex_lock(&g_tx_mu);
    IOReturn r = IOHIDDeviceSetReport(device, type, reportID, report, reportLength);
    if (g_verbose)
        log_line(report, reportLength, "%.3f OUT type=%d id=%ld len=%ld ret=0x%08x ",
                 now_ms(), (int)type, (long)reportID, (long)reportLength, r);
    if (type == kIOHIDReportTypeOutput && reportLength >= 3 && report[0] == 2) {
        if (!g_tx_device) {
            pthread_mutex_lock(&g_identity_mu);
            if (device == g_identity_device) {
                CFRetain(device);
                g_tx_device = device;
            }
            pthread_mutex_unlock(&g_identity_mu);
        }
        if (device == g_tx_device) {
            g_at_boundary = (report[2] & 0x80) &&
                            (r == kIOReturnSuccess || (uint32_t)r == 0xe0005000);
        }
        if (device == g_tx_device && g_at_boundary) {
            meter_cleanup_conflicts(device, report, (size_t)reportLength, 1);
            iq_flush(device);
        }
    }
    pthread_mutex_unlock(&g_tx_mu);
    return r;
}

// ---- device -> host (wrap the app's callback) ----
// Each registration owns the callback AND its original context. A global callback
// pairs one device's function with another device's context after reconnects or
// when multiple HID devices register. Contexts remain alive for late callbacks;
// their small allocation is released with the host process, never during delivery.
struct input_registration {
    IOHIDReportCallback callback;
    void *context;
    IOHIDDeviceRef device;
    uint8_t message[IDENTITY_MAX + 8];
    size_t message_length;
    int message_active;
};

static void my_input_trampoline(void *context, IOReturn result, void *sender,
                                IOHIDReportType type, uint32_t reportID,
                                uint8_t *report, CFIndex reportLength) {
    struct input_registration *registration = context;
    // The app owns the supplied IOHID buffer and may mutate/reuse it in its
    // callback. Snapshot raw bytes, deliver to the app immediately, then perform
    // optional bridge work on our copy. FIFO/disk latency must never precede
    // host delivery, and app mutations must not leak into the mirrored stream.
    uint8_t snapshot[1024];
    int captured = report && reportLength > 0 && reportLength <= sizeof(snapshot);
    if (captured) memcpy(snapshot, report, (size_t)reportLength);
    registration->callback(registration->context, result, sender, type,
                           reportID, report, reportLength);
    int callback_errno = errno;
    if (captured) {
        // Observe full Version messages without querying/rekeying the device.
        if (reportLength >= 3 && snapshot[0] == 1 && snapshot[1] <= reportLength - 3) {
            size_t count = snapshot[1];
            unsigned flags = snapshot[2];
            if (flags & 0x40) { registration->message_length = 0; registration->message_active = 1; }
            if (registration->message_active) {
                if (count > sizeof(registration->message) - registration->message_length)
                    registration->message_active = 0;
                else {
                    memcpy(registration->message + registration->message_length, snapshot + 3, count);
                    registration->message_length += count;
                }
                if ((flags & 0x80) && registration->message_active) {
                    size_t size = registration->message_length;
                    if (size >= 8 && registration->message[size-8] == 10 && registration->message[size-7] == 0)
                        identity_record(registration->device, registration->message, size-8);
                    registration->message_active = 0;
                }
            }
        }
        if (g_verbose)
            log_line(snapshot, reportLength, "%.3f IN  id=%ld len=%ld ",
                     now_ms(), (long)reportID, (long)reportLength);
        forward_report(snapshot, (long)reportLength);
    }
    errno = callback_errno;

}

static void my_RegisterInputReportCallback(IOHIDDeviceRef device, uint8_t *report,
                                           CFIndex reportLength,
                                           IOHIDReportCallback callback,
                                           void *context) {
    // NULL is IOKit's unregister operation: preserve it exactly. Installing a
    // trampoline here instead leaves delivery active during the app's teardown.
    if (!callback) {
        identity_clear(device);
        IOHIDDeviceRegisterInputReportCallback(device, report, reportLength,
                                               NULL, context);
        return;
    }
    struct input_registration *registration = malloc(sizeof(*registration));
    if (!registration) {
        // Mirroring is optional; never break the app's callback on allocation failure.
        IOHIDDeviceRegisterInputReportCallback(device, report, reportLength,
                                               callback, context);
        return;
    }
    pthread_mutex_lock(&g_identity_mu);
    if (!g_identity_device) g_identity_device = device;
    pthread_mutex_unlock(&g_identity_mu);
    registration->callback = callback;
    registration->context = context;
    registration->device = device;
    registration->message_length = 0;
    registration->message_active = 0;
    IOHIDDeviceRegisterInputReportCallback(device, report, reportLength,
                                           my_input_trampoline, registration);
}

// ---- interpose table ----
#ifndef QC_INTERPOSE_TEST
__attribute__((used))
static struct { const void *replacement; const void *replacee; }
interposers[] __attribute__((section("__DATA,__interpose"))) = {
    { (const void *)my_SetReport, (const void *)IOHIDDeviceSetReport },
    { (const void *)my_DeviceOpen, (const void *)IOHIDDeviceOpen },
    { (const void *)my_DeviceClose, (const void *)IOHIDDeviceClose },
    { (const void *)my_RegisterInputReportCallback,
      (const void *)IOHIDDeviceRegisterInputReportCallback },
};
#endif
