#!/usr/bin/env python3
"""Ergaenzt movies.pack um kleinere Schriftbilder fuer Japanisch, Koreanisch und
Chinesisch (NotoSans.. SDF Atlas in resources.assets, 16 Bilder zu je 16 MiB).
Das Spiel laedt zeitweise alle zugleich, auch auf Deutsch. Die Buchstaben stehen
in Anteilen der Bildgroesse in der Schrift, ein kleineres Bild passt also.
Der Dump und das alte Pack werden nur gelesen.
Aufruf: mouse_fonts.py <romfs> <movies.pack> <neues.pack> [Kante, sonst 1024]
Neben mouse_textures.py und mouse_bundles.py."""
import os
import re
import struct
import sys

import UnityPy
from PIL import Image

import mouse_bundles as M
import mouse_textures as T

BASE = "resources.assets"
NAME = re.compile(r"^NotoSans(JP|KR|SC|TC)-.* SDF Atlas$")


def smaller(data, w, side):
    """Kachelung aufloesen, verkleinern, wieder kacheln (ein Byte je Punkt)."""
    lin = b"".join([data[a:a + 16] for a in T.order(w, w)])
    im = Image.frombytes("L", (w, w), lin).resize((side, side), Image.BOX)
    px, out = im.tobytes(), bytearray(T.layout(side, side, 1, 1)[1])
    for i, a in enumerate(T.order(side, side)):
        out[a:a + 16] = px[16 * i:16 * i + 16]
    return bytes(out)


def main():
    if len(sys.argv) not in (4, 5):
        sys.exit(__doc__)
    rom, old, out = sys.argv[1:4]
    side = int(sys.argv[4]) if len(sys.argv) == 5 else 1024
    if side not in (512, 1024, 2048):
        sys.exit("Kante: 512, 1024 oder 2048")
    if os.path.abspath(old) == os.path.abspath(out):
        sys.exit("Das neue Pack braucht einen anderen Namen")
    path, rel = os.path.join(rom, "Data", BASE), "Data/" + BASE
    with open(path, "rb") as f:
        whole = f.read()
    rlen = os.path.getsize(path + ".resS")
    entries = M.read_pack(old)  # Pfad, Dateigroesse, Lage, Laenge, Lage im Pack, Pruefwert
    edits, images, skip = [], [], []
    spans = []
    for o in UnityPy.load(path).objects:
        if o.type.name not in ("Texture2D", "Cubemap"):
            continue
        t = o.read_typetree()
        sd = t.get("m_StreamData") or {}
        off, size = sd.get("offset", 0), sd.get("size", 0)
        name, w, h = str(t.get("m_Name", "")), t["m_Width"], t["m_Height"]
        if size:
            spans.append((off, off + size, o.path_id))
        if not NAME.match(name):
            continue
        blob = bytes(t.get("m_PlatformBlob") or b"")
        if (t["m_TextureFormat"] != 1 or t["m_MipCount"] != 1 or t.get("m_IsReadable") or w != h
                or w <= side or sd.get("path") != BASE + ".resS" or size != t["m_CompleteImageSize"]
                or T.layout(w, h, 1, 1) != (blob, size) or off + size > rlen):
            skip.append(name)
            continue
        raw, at = bytes(o.get_raw_data()), o.byte_start
        if whole[at:at + len(raw)] != raw or bytes(o.save_typetree(t)) != raw:
            skip.append(name)
            continue
        nb, ns = T.layout(side, side, 1, 1)
        t.update(m_Width=side, m_Height=side, m_CompleteImageSize=ns,
                 m_PlatformBlob=list(nb) if isinstance(t["m_PlatformBlob"], list) else nb)
        t["m_StreamData"] = dict(sd, size=ns)
        new = bytes(o.save_typetree(t))
        if len(new) != len(raw):
            skip.append(name)
            continue
        d = [i for i in range(len(raw)) if raw[i] != new[i]]
        lo, hi = d[0] & ~3, (d[-1] | 3) + 1
        edits.append((at + lo, raw[lo:hi], new[lo:hi]))
        with open(path + ".resS", "rb") as f:
            f.seek(off)
            data = f.read(size)
        small = smaller(data, w, side)
        images.append((off, small, T.fnv64(data[:min(4096, len(small))]), o.path_id, size))
        print("   %s: %d -> %d" % (name, w, side), flush=True)
    if skip:
        print("Ausgelassen:", skip)
    if not edits:
        sys.exit("keine passenden Schriftbilder, nichts geschrieben")
    for off, _, _, i, size in images:
        if any(a < off + size and off < b and k != i for a, b, k in spans):
            sys.exit("Bilddaten mehrfach benutzt, nichts geschrieben")
        if any(e[0] == rel + ".resS" and e[2] < off + size and off < e[2] + e[3] for e in entries):
            sys.exit("Schriftbild schon im Pack, nichts geschrieben")
    # Eine geaenderte Beschreibung liegt frei oder in einem Bereich, den das Pack schon hat.
    items = [[e[0], e[1], e[2], e[3], e[5], e[4], None] for e in entries]
    inside = 0
    with open(old, "rb") as f:
        for at, a, b in sorted(edits):
            hit = [e for e in items if e[0] == rel and e[2] < at + len(a) and at < e[2] + e[3]]
            if not hit:
                items.append([rel, len(whole), at, len(b), T.fnv64(a[:4096]), 0, b])
                continue
            e = hit[0]
            if len(hit) > 1 or at < e[2] or at + len(a) > e[2] + e[3]:
                sys.exit("Beschreibung liegt halb in einem Bereich, nichts geschrieben")
            if e[6] is None:
                f.seek(e[5])
                e[6] = f.read(e[3])
            p = at - e[2]
            if e[6][p:p + len(a)] != a:
                sys.exit("Beschreibung im Pack ist schon anders, nichts geschrieben")
            e[6] = e[6][:p] + b + e[6][p + len(a):]
            inside += 1
    items += [[rel + ".resS", rlen, off, len(d), c, 0, d] for off, d, c, _, _ in images]
    items.sort(key=lambda e: (e[0].encode(), e[2]))
    for a, b in zip(items, items[1:]):
        if a[0] == b[0] and a[2] + a[3] > b[2]:
            sys.exit("Bereiche ueberlappen, nichts geschrieben")
    total = T.HEADER + T.ENTRY * len(items) + sum(e[3] for e in items)
    if len(items) > M.MAX_RANGES or total >= 0xFFFF0000:
        sys.exit("Pack zu gross, nichts geschrieben")
    at = T.HEADER + T.ENTRY * len(items)
    with open(old, "rb") as src, open(out + ".neu", "wb") as f:
        f.write(b"O2NROVL1" + struct.pack("<II", len(items), T.ENTRY))
        for p, length, off, n, check, _, _ in items:
            f.write((p.encode().ljust(0x100, b"\0") + struct.pack(
                "<5Q", length, off, n, at, check)).ljust(T.ENTRY, b"\0"))
            at += n
        for _, _, _, n, _, pos, data in items:
            if data is not None:
                f.write(data)
                continue
            src.seek(pos)
            while n:
                d = src.read(min(n, 1 << 22))
                if not d:
                    sys.exit("Pack ist abgeschnitten, nichts geschrieben")
                f.write(d)
                n -= len(d)
    if os.path.getsize(out + ".neu") != total:
        sys.exit("Laenge des neuen Packs falsch, nichts geschrieben")
    os.replace(out + ".neu", out)
    print("ok: %d Schriftbilder, %.0f -> %.0f MiB; %d Beschreibungen in alten Bereichen" % (
        len(edits), sum(i[4] for i in images) / T.MIB, sum(len(i[1]) for i in images) / T.MIB, inside))
    print("ok: %d Bereiche (vorher %d), %.1f MiB, %s" % (len(items), len(entries), total / T.MIB, out))


if __name__ == "__main__":
    main()
