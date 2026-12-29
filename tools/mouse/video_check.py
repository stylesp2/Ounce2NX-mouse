#!/usr/bin/env python3
"""Liest nur. Aufruf: video_check.py <checkout> <exefs-Ordner> <romfs-Ordner>
Nennt die Videos in den Spieldateien (Format, Groesse, Dauer) und die
Video-Funktionen, die die Module des Spiels bestimmen oder rufen."""
import mmap
import os
import re
import struct
import sys

sys.path.insert(0, os.path.join(os.path.abspath(sys.argv[1]), "tools", "shaders"))
import o2n_shextract as X  # noqa: E402

CONT = (b"moov", b"trak", b"mdia", b"minf", b"stbl")
WANT = re.compile(r"nn5codec.*(Vp[89]|H264|Av1|DecoderImage|DecodeImage|DecoderOutputImage|5video)"
                  r"|nn6syncpt|nn2gs.*(NativeSync|NativeImage)|nn5movie|5movie")


def vint(d, p, keep):
    b = d[p]
    n = 1
    while n <= 8 and not b & (0x80 >> (n - 1)):
        n += 1
    if n > 8:
        return None, p + 1
    v = b if keep else b & ((0x80 >> (n - 1)) - 1)
    for k in range(1, n):
        v = v << 8 | d[p + k]
    if not keep and v == (1 << (7 * n)) - 1:
        v = -1
    return v, p + n


def webm(d, at):
    r = {"scale": 1000000, "tracks": []}
    lim = min(len(d), at + (4 << 20))

    def walk(p, end, tr):
        while p < end:
            i, p = vint(d, p, True)
            if i is None or p >= end:
                return
            n, p = vint(d, p, False)
            if n is None:
                return
            e = end if n < 0 else min(p + n, end)
            v = lambda: int.from_bytes(d[p:p + n], "big")  # noqa: E731
            if i == 0x18538067:
                r["size"] = p + n - at if n >= 0 else 0
                walk(p, min(e, lim), tr)
            elif i in (0x1549A966, 0x1654AE6B, 0xE0, 0xE1):
                walk(p, e, tr)
            elif i == 0xAE:
                t = {}
                r["tracks"].append(t)
                walk(p, e, t)
            elif i == 0x2AD7B1:
                r["scale"] = v()
            elif i == 0x4489:
                r["dur"] = struct.unpack(">f" if n == 4 else ">d", d[p:p + n])[0]
            elif i == 0x1F43B675:
                return
            elif tr is not None and i == 0x86:
                tr["codec"] = d[p:p + n].decode("ascii", "replace")
            elif tr is not None and i in (0xB0, 0xBA, 0x23E383, 0x9F, 0x53C0):
                tr[{0xB0: "w", 0xBA: "h", 0x23E383: "ns", 0x9F: "ch", 0x53C0: "alpha"}[i]] = v()
            p = e
    walk(at, lim, None)
    s = []
    for t in r["tracks"]:
        a = t.get("codec", "?")
        if "w" in t:
            a += " %dx%d" % (t["w"], t.get("h", 0))
        if t.get("ns"):
            a += " %.2f/s" % (1e9 / t["ns"])
        if t.get("alpha"):
            a += " mit Alpha"
        if t.get("ch"):
            a += " %d Kanal" % t["ch"]
        s.append(a)
    return "webm", r.get("size", 0), r.get("dur", 0) * r["scale"] / 1e9, ", ".join(s) or "keine Spur gelesen"


def mp4(d, at):
    out, last = [], {"dur": 0, "end": at}

    def box(p, end, top):
        while p + 8 <= end:
            n, k, h = struct.unpack(">I", d[p:p + 4])[0], d[p + 4:p + 8], 8
            if n == 1:
                n, h = struct.unpack(">Q", d[p + 8:p + 16])[0], 16
            if n < h or p + n > end or not re.fullmatch(rb"[\x20-\x7e\xa9]{4}", k):
                return
            b = p + h
            if k in CONT:
                box(b, p + n, False)
            elif k == b"mvhd":
                o = 20 if d[b] else 12
                sc = struct.unpack(">I", d[b + o:b + o + 4])[0]
                du = struct.unpack(">Q" if d[b] else ">I", d[b + o + 4:b + o + (12 if d[b] else 8)])[0]
                last["dur"] = du / sc if sc else 0
            elif k == b"stts" and struct.unpack(">I", d[b + 4:b + 8])[0]:
                last["n"], last["d"] = struct.unpack(">II", d[b + 8:b + 16])
            elif k == b"stsd":
                q, c = b + 8, d[b + 12:b + 16].decode("ascii", "replace")
                w, h2 = struct.unpack(">HH", d[q + 32:q + 36])
                video = c[:3] in ("avc", "hvc", "hev", "vp0", "av0")
                out.append(c + (" %dx%d" % (w, h2) if video else ""))
                j = d.find(b"avcC", q, p + n)
                if video and j > 0:
                    out[-1] += " Profil %d Stufe %.1f" % (d[j + 5], d[j + 7] / 10)
            p += n
            if top:
                last["end"] = p
    box(at, len(d), True)
    return "mp4", last["end"] - at, last["dur"], ", ".join(out) or "keine Spur gelesen"


def videos(root):
    n = seen = 0
    for base, _, names in sorted(os.walk(root)):
        for name in sorted(names):
            p = os.path.join(base, name)
            if name.lower().endswith((".wem", ".bnk", ".json", ".ress", ".assets")) or os.path.getsize(p) < 64:
                continue
            seen += 1
            with open(p, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
                hits = []
                for sig in (b"\x1a\x45\xdf\xa3", b"ftyp"):
                    q = d.find(sig)
                    while q >= 0:
                        if sig == b"ftyp":
                            if q >= 4 and 8 <= struct.unpack(">I", d[q - 4:q])[0] <= 256 and \
                                    re.fullmatch(rb"[a-zA-Z0-9 ]{4}", d[q + 4:q + 8]):
                                hits.append((q - 4, mp4))
                        elif re.search(rb"webm|matroska", d[q:q + 64]):
                            hits.append((q, webm))
                        q = d.find(sig, q + 4)
                for at, fn in sorted(hits, key=lambda h: h[0]):
                    try:
                        kind, size, dur, what = fn(d, at)
                    except (IndexError, struct.error, ValueError) as e:
                        kind, size, dur, what = "?", 0, 0, "nicht lesbar (%s)" % e
                    n += 1
                    print("%s +0x%x: %s, 0x%x Bytes, %.1f s, %s" % (
                        os.path.relpath(p, root), at, kind, size, dur, what))
    print("%d Videos in %d durchsuchten Dateien" % (n, seen))


def names(path):
    img = bytes(X.nso_image(path))
    u32 = lambda o: struct.unpack_from("<I", img, o)[0]  # noqa: E731
    u64 = lambda o: struct.unpack_from("<Q", img, o)[0]  # noqa: E731
    mod = u32(4)
    dyn, tags = mod + struct.unpack_from("<i", img, mod + 4)[0], {}
    while dyn + 16 <= len(img) and u64(dyn):
        tags[u64(dyn)] = u64(dyn + 8)
        dyn += 16
    st, sy = tags[5], tags[6]
    for i in range((st - sy) // 24):
        o = st + u32(sy + 24 * i)
        n = img[o:img.index(b"\0", o)].decode("ascii", "replace")
        if WANT.search(n):
            shndx = struct.unpack_from("<H", img, sy + 24 * i + 6)[0]
            yield n, u64(sy + 24 * i + 8) if shndx else None


def main():
    videos(sys.argv[3])
    for m in ("main", "subsdk0", "subsdk1", "subsdk2", "sdk"):
        p = os.path.join(sys.argv[2], m)
        if not os.path.exists(p):
            continue
        print("\n== %s" % m)
        for n, a in sorted(names(p), key=lambda t: (t[1] is None, t[0])):
            print("%-10s %s" % ("ruft" if a is None else "%x" % a, n))


if __name__ == "__main__":
    main()
