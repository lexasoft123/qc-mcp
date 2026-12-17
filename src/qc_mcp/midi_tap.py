"""Read the optional macOS PatchbayQC CoreMIDI driver. No port routing or forwarding."""
import ctypes as c
import struct


class Decoder:
    """CoreMIDI packets can contain multiple messages or a fragment of a SysEx."""
    def __init__(self):
        self.data = []
        self.size = 0

    def feed(self, raw):
        for b in raw:
            if b >= 248:
                yield [b], 1
                continue
            if b == 247 and self.data and self.data[0] == 240:
                if self.size < 16:
                    self.data.append(b)
                yield self.data, self.size + 1
                self.data = []
                continue
            if b >= 128:
                self.data, self.size = [b], 1
            elif self.data:
                self.size += 1
                if self.size <= 16:
                    self.data.append(b)
            else:
                continue
            status = self.data[0]
            if status == 240:
                continue
            length = (2 if 192 <= status < 224 else 3) if status < 240 else {241: 2, 242: 3, 243: 2}.get(status, 1)
            if self.size == length:
                yield self.data, self.size
                self.data, self.size = ([status], 1) if status < 240 else ([], 0)


class Tap:
    def __init__(self):
        cf = self.cf = c.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
        ptr = c.c_void_p
        cf.CFStringCreateWithCString.restype = cf.CFMessagePortCreateRemote.restype = ptr
        cf.CFDataGetLength.restype = c.c_long
        cf.CFDataGetBytePtr.restype = ptr
        self.mode = ptr.in_dll(cf, 'kCFRunLoopDefaultMode')
        name = ptr(cf.CFStringCreateWithCString(None, b'com.lexasoft.patchbay.qctap', 0x08000100))
        self.port = ptr(cf.CFMessagePortCreateRemote(None, name))
        cf.CFRelease(name)
        self.decoder = Decoder()
        self.active = bool(self.port and self.request(1)[:1] == b'\x01')

    def request(self, op):
        reply = c.c_void_p()
        timeout = c.c_double(0.25)
        rc = self.cf.CFMessagePortSendRequest(self.port, op, None, timeout, timeout,
                                               self.mode if op else None, c.byref(reply))
        if not reply:
            return b'' if not rc else b'\0'
        try:
            return c.string_at(self.cf.CFDataGetBytePtr(reply), self.cf.CFDataGetLength(reply))
        finally:
            self.cf.CFRelease(reply)

    def poll(self, record):
        blob = self.request(2)
        if not blob:
            return 0
        if len(blob) < 5 or blob[0] != 1:
            self.active = False
            return 0
        lost, = struct.unpack_from('<I', blob, 1)
        if lost:
            self.decoder = Decoder()
        pos = 5
        while pos + 10 <= len(blob):
            at, size = struct.unpack_from('<QH', blob, pos)
            pos += 10
            if pos + size > len(blob):
                return lost + 1
            for packet, length in self.decoder.feed(blob[pos:pos + size]):
                record('qcDest', packet, at=at, size=length)
            pos += size
        return lost

    def close(self):
        if self.port:
            if self.active:
                self.request(0)
            self.cf.CFRelease(self.port)
            self.port = None
        self.active = False
