// CoreMIDI v2 observer. No virtual source: an "all inputs" track must never echo this traffic.
#include <CoreMIDI/MIDIDriver.h>
#include <stdatomic.h>
#include <string.h>
#include <time.h>

static MIDIDriverInterface table;
static MIDIDriverInterface *driver = &table;
static CFMessagePortRef port;
static CFRunLoopSourceRef source;
static CFRunLoopTimerRef timer;
static atomic_uint target, dropped;
static atomic_flag busy = ATOMIC_FLAG_INIT;
static CFAbsoluteTime lastRead;
static bool enabled;

// Wire format: status, dropped count (u32), then (ms u64, size u16, bytes) records.
static uint8_t buffer[65536];
static size_t used = 5;

static OSStatus observe(MIDIDriverRef self, MIDIEndpointRef dest, const MIDIPacketList *list) {
    if (!dest || dest != atomic_load(&target)) return 0;
    if (atomic_flag_test_and_set(&busy)) {
        atomic_fetch_add(&dropped, list->numPackets);
        return 0;
    }
    const MIDIPacket *p = list->packet;
    uint64_t ms = clock_gettime_nsec_np(CLOCK_REALTIME) / 1000000;
    for (UInt32 i = 0; i < list->numPackets; ++i, p = MIDIPacketNext(p)) {
        if (used + 10 + p->length > sizeof buffer) {
            atomic_fetch_add(&dropped, 1);
            continue;
        }
        memcpy(buffer + used, &ms, 8);
        memcpy(buffer + used + 8, &p->length, 2);
        memcpy(buffer + used + 10, p->data, p->length);
        used += 10 + p->length;
    }
    atomic_flag_clear(&busy);
    return 0;
}

static MIDIEndpointRef findQC(void) {
    MIDIEndpointRef found = 0;
    ItemCount count = MIDIGetNumberOfDestinations();
    for (ItemCount i = 0; i < count; ++i) {
        MIDIEndpointRef dest = MIDIGetDestination(i);
        MIDIEntityRef entity = 0;
        CFStringRef name = NULL;
        if (MIDIEndpointGetEntity(dest, &entity) || !entity ||
            MIDIObjectGetStringProperty(dest, kMIDIPropertyName, &name) || !name) continue;
        bool qc = CFEqual(name, CFSTR("Quad Cortex")) ||
            CFStringCompare(name, CFSTR("Quad Cortex Mini"), kCFCompareCaseInsensitive) == 0;
        CFRelease(name);
        if (!qc) continue;
        if (found) return 0;
        found = dest;
    }
    return found;
}

static void disable(void) {
    atomic_store(&target, 0);
    if (enabled) MIDIDriverEnableMonitoring(&driver, false);
    enabled = false;
}

static void check(CFRunLoopTimerRef t, void *ctx) {
    if (!enabled) return;
    if (CFAbsoluteTimeGetCurrent() - lastRead > 2 || findQC() != atomic_load(&target)) disable();
}

static CFDataRef request(CFMessagePortRef p, SInt32 op, CFDataRef data, void *ctx) {
    if (op == 0) { disable(); return NULL; }
    if (op != 1 && op != 2) return NULL;
    if (op == 1) {
        disable();
        MIDIEndpointRef dest = findQC();
        if (dest && !MIDIDriverEnableMonitoring(&driver, true)) {
            enabled = true;
            atomic_store(&target, dest);
        }
    }
    lastRead = CFAbsoluteTimeGetCurrent();
    if (atomic_flag_test_and_set(&busy)) return CFDataCreate(NULL, NULL, 0);
    uint32_t lost = atomic_exchange(&dropped, 0);
    if (op == 1 || !enabled) { used = 5; lost = 0; }
    buffer[0] = enabled;
    memcpy(buffer + 1, &lost, 4);
    CFDataRef reply = CFDataCreate(NULL, buffer, used);
    used = 5;
    atomic_flag_clear(&busy);
    return reply;
}

static OSStatus start(MIDIDriverRef self, MIDIDeviceListRef devices) {
    if (port) return 0;
    port = CFMessagePortCreateLocal(NULL, CFSTR("com.lexasoft.patchbay.qctap"), request, NULL, NULL);
    if (!port) return -1;
    source = CFMessagePortCreateRunLoopSource(NULL, port, 0);
    CFRunLoopAddSource(CFRunLoopGetCurrent(), source, kCFRunLoopCommonModes);
    timer = CFRunLoopTimerCreate(NULL, CFAbsoluteTimeGetCurrent() + 1, 1, 0, 0, check, NULL);
    CFRunLoopAddTimer(CFRunLoopGetCurrent(), timer, kCFRunLoopCommonModes);
    return 0;
}

static OSStatus stop(MIDIDriverRef self) {
    disable();
    if (timer) { CFRunLoopTimerInvalidate(timer); CFRelease(timer); timer = NULL; }
    if (source) { CFRunLoopSourceInvalidate(source); CFRelease(source); source = NULL; }
    if (port) { CFMessagePortInvalidate(port); CFRelease(port); port = NULL; }
    return 0;
}

static atomic_uint refs;
static ULONG retain(void *self) { return ++refs; }
static ULONG release(void *self) { return --refs; }
static HRESULT query(void *self, REFIID iid, LPVOID *out) {
    CFUUIDRef id = CFUUIDCreateFromUUIDBytes(NULL, iid);
    bool ok = CFEqual(id, kMIDIDriverInterface2ID) || CFEqual(id, IUnknownUUID);
    CFRelease(id);
    *out = ok ? self : NULL;
    if (ok) retain(self);
    return ok ? S_OK : E_NOINTERFACE;
}

static OSStatus flush(MIDIDriverRef self, MIDIEndpointRef dest, void *a, void *b) { return 0; }
static OSStatus enableSource(MIDIDriverRef self, MIDIEndpointRef src, Boolean on) { return 0; }
static OSStatus sendPackets(MIDIDriverRef self, const MIDIPacketList *list, void *a, void *b) { return 0; }
static OSStatus configure(MIDIDriverRef self, MIDIDeviceRef device) { return 0; }

static MIDIDriverInterface table = {
    .QueryInterface = query, .AddRef = retain, .Release = release,
    .Start = start, .Stop = stop, .Monitor = observe, .Flush = flush,
    .Configure = configure, .Send = sendPackets, .EnableSource = enableSource
};

void *PatchbayFactory(CFAllocatorRef allocator, CFUUIDRef type) {
    if (!CFEqual(type, kMIDIDriverTypeID)) return NULL;
    retain(&driver);
    return &driver;
}
