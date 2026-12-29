#!/usr/bin/env python3
"""Liest nur: die Asset-Pakete (.bundle), die das Spiel laut last.log geladen
hat: Aufbau, Pruefsummen und die Groesse ihrer Texturen und Modelle.
Aufruf: bundle_check.py <romfs> <last.log>   (neben mouse_textures.py)"""
import collections
import concurrent.futures as cf
import os
import re
import struct
import sys
import zlib

import lz4.block
import UnityPy

import mouse_textures as T

MIB = 1 << 20


def cstr(d, p):
    e = d.index(b"\0", p)
    return d[p:e].decode("utf-8", "replace"), e + 1


def unpack(b, size, kind):
    if kind == 0:
        return b
    if kind in (2, 3):
        return lz4.block.decompress(b, uncompressed_size=size)
    raise ValueError("Kompression %d" % kind)


def archive(d):
    """UnityFS: Kopf, Bloecke, Eintraege und die entpackten Daten."""
    sig, p = cstr(d, 0)
    if sig != "UnityFS":
        raise ValueError(sig)
    ver = struct.unpack_from(">I", d, p)[0]
    _, p = cstr(d, p + 4)
    eng, p = cstr(d, p)
    size, ci, ui, flags = struct.unpack_from(">qIII", d, p)
    p += 20
    if ver >= 7:
        p = -(-p // 16) * 16
    at = len(d) - ci if flags & 0x80 else p
    info = unpack(d[at:at + ci], ui, flags & 63)
    if not flags & 0x80:
        p += ci
    if flags & 0x200:
        p = -(-p // 16) * 16
    n = struct.unpack_from(">i", info, 16)[0]
    blocks = [struct.unpack_from(">IIH", info, 20 + 10 * i) for i in range(n)]
    q = 20 + 10 * n
    m = struct.unpack_from(">i", info, q)[0]
    q, nodes = q + 4, []
    for _ in range(m):
        off, length, fl = struct.unpack_from(">qqI", info, q)
        name, q = cstr(info, q + 20)
        nodes.append((off, length, fl, name))
    out, start = [], p
    for us, cs, fl in blocks:
        out.append(unpack(d[p:p + cs], us, fl & 63))
        p += cs
    return dict(version=ver, engine=eng, size=size, flags=flags, blocks=blocks, nodes=nodes,
                info=(at, ci, ui), start=start, end=p, hash=info[:16], data=b"".join(out))


def look(path):
    with open(path, "rb") as f:
        d = f.read()
    try:
        a = archive(d)
    except Exception as e:  # noqa: BLE001
        return path, "%s: %s" % (type(e).__name__, e), None, []
    data = a.pop("data")
    a["crc"] = zlib.crc32(data)
    a["filecrc"] = zlib.crc32(d)
    a["raw"], a["file"] = len(data), len(d)
    a["kinds"] = sorted({fl & 63 for _, _, fl in a["blocks"]})
    a["block"] = max((b[0] for b in a["blocks"]), default=0)
    a["tail"] = len(d) - max(a["end"], a["info"][0] + a["info"][1])
    rows, used = [], set()
    for o in UnityPy.load(path).objects:
        k = o.type.name
        if k not in ("Texture2D", "Cubemap", "Mesh", "Texture2DArray", "Sprite", "SpriteAtlas"):
            continue
        t = o.read_typetree()
        if k.startswith("Sprite"):
            continue
        sd = t.get("m_StreamData") or {}
        if k == "Mesh":
            v = t.get("m_VertexData") or {}
            z = (sd.get("size") or len(v.get("m_DataSize") or b"")) + len(t.get("m_IndexBuffer") or b"")
            rows.append((k, z, z, "Modell", str(t.get("m_Name", ""))[:44], "", bool(t.get("m_IsReadable"))))
            continue
        z = sd.get("size") or t.get("m_CompleteImageSize") or t.get("m_DataSize") or 0
        note, after = "andere Art", z
        if k in ("Texture2D", "Cubemap"):
            base = os.path.basename(sd.get("path", ""))[:-5]
            t2 = dict(t, m_StreamData=dict(sd, path=base + ".resS"))
            r = T.plan(t2, k, base)
            if isinstance(r, str):
                note = r
            else:
                after = r[3]
                note = "halbe Stufe" if r[2] and r[2][0] is T.job_half else "kleiner"
        rows.append((k, z, after, note, str(t.get("m_Name", ""))[:44], "%dx%d F%d S%d" % (
            t.get("m_Width", 0), t.get("m_Height", 0), t.get("m_TextureFormat", t.get("m_Format", 0)),
            t.get("m_MipCount", 0)), bool(t.get("m_IsReadable"))))
    return path, None, a, rows


def main():
    rom, log = sys.argv[1], sys.argv[2]
    names = []
    for l in open(log, errors="replace"):
        m = re.search(r"romfs: first read of (.+?\.bundle): 0x", l)
        if m and m[1] not in names:
            names.append(m[1])
    with open(os.path.join(rom, "Data/StreamingAssets/aa/catalog.bin"), "rb") as f:
        cat = f.read()
    res = []
    with cf.ProcessPoolExecutor(max(1, min(6, (os.cpu_count() or 2) - 2))) as ex:
        for n, r in enumerate(ex.map(look, [os.path.join(rom, x) for x in names])):
            res.append(r)
            print("... %d von %d" % (n + 1, len(names)), file=sys.stderr, end="\r", flush=True)
    print(file=sys.stderr)
    good = [r for r in res if not r[1]]
    print("%d Pakete, %d gelesen, Fehler: %s" % (len(res), len(good), dict(
        collections.Counter(r[1] for r in res if r[1]))))
    print("auf der Karte %.1f MiB, entpackt %.1f MiB" % (
        sum(r[2]["file"] for r in good) / MIB, sum(r[2]["raw"] for r in good) / MIB))

    print("\n##### 1 Aufbau")
    for k, n in collections.Counter((r[2]["version"], r[2]["engine"], hex(r[2]["flags"]), str(r[2]["kinds"]),
                                     r[2]["block"], len(r[2]["nodes"]), r[2]["size"] - r[2]["file"],
                                     r[2]["tail"], r[2]["hash"] == bytes(16)) for r in good).most_common(12):
        print("%4d x Version %s %s Kopf %s Bloecke %s bis %d Eintraege %d Laenge %+d Rest %d Hash leer %s" % ((n,) + k))

    print("\n##### 2 Pruefsummen im Katalog (%d Bytes)" % len(cat))
    for what in ("crc", "filecrc"):
        le = sum(struct.pack("<I", r[2][what]) in cat for r in good)
        be = sum(struct.pack(">I", r[2][what]) in cat for r in good)
        print("%s: %d vorwaerts, %d rueckwaerts von %d" % (what, le, be, len(good)))
    r = good[0]
    base = os.path.splitext(os.path.basename(r[0]))[0].encode()
    print("Groesse im Katalog: %d von %d" % (sum(struct.pack("<I", r[2]["file"]) in cat for r in good), len(good)))
    print("Beispiel %s crc %08x Datei %d" % (base.decode(), r[2]["crc"], r[2]["file"]))
    p = cat.find(struct.pack("<I", r[2]["file"]))
    if p >= 0:
        print("um die Groesse: %s" % cat[max(0, p - 32):p + 32].hex())

    rows = [(os.path.basename(r[0]),) + x for r in good for x in r[3]]
    print("\n##### 3 Inhalt")
    g = collections.defaultdict(lambda: [0, 0, 0])
    for x in rows:
        k = (x[1], x[4], "lesbar" if x[7] else "")
        g[k][0] += 1
        g[k][1] += x[2]
        g[k][2] += x[3]
    for k, (n, a, b) in sorted(g.items(), key=lambda x: -x[1][1]):
        print("%7.1f -> %7.1f MiB %5d  %s, %s %s" % ((a / MIB, b / MIB, n) + k))

    print("\n##### 4 Die Pakete mit den meisten Bild- und Modelldaten")
    s = collections.defaultdict(lambda: [0, 0])
    for x in rows:
        s[x[0]][0] += x[2]
        s[x[0]][1] += x[3]
    for k, (a, b) in sorted(s.items(), key=lambda x: -x[1][0])[:45]:
        print("%7.1f -> %6.1f MiB  %s" % (a / MIB, b / MIB, k[:60]))

    print("\n##### 5 Die 50 groessten")
    for x in sorted(rows, key=lambda x: -x[2])[:50]:
        print("%6.1f MiB %s %s %s [%s] %s" % (x[2] / MIB, x[1], x[6], x[5], x[4], x[0][:12]))
    print("ENDE")


if __name__ == "__main__":
    main()
