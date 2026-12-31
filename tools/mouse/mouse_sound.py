#!/usr/bin/env python3
"""Entlastet die Ton-Engine (Wwise) von MOUSE: P.I. For Hire ueber movies.pack.

Das Spiel mischt allen Ton in einem Thread und geht fuer jedes Stueck Ton alle
Klangquellen des Levels durch. In grossen Leveln wird er auf der Switch 1 nicht
rechtzeitig fertig, und es rauscht. Hier rechnet er in Stuecken von 1024 statt
512 Werten, mit 2 statt 4 Stuecken Vorrat: halb so viele Durchgaenge bei
gleicher Verzoegerung. Kein Geraeusch faellt weg.
Der Dump wird nur gelesen; das alte Pack bleibt, wie es ist.
Aufruf: mouse_sound.py <romfs> <altes.pack> <neues.pack>"""
import os
import struct
import sys

HEADER, ENTRY, MAX_RANGES = 16, 0x140, 4096
ASSETS = "Data/sharedassets0.assets"
# Name, Lage des Objekts, darin: Zahl der Wege (255), Befehlsliste (256 KiB) und
# Werte je Stueck; Abtastrate und Stuecke im Vorrat.
SETTINGS = [
    (b"Switch2", 0x1B6F20, 0xB78, 0xBA0),
    (b"AkWwiseInitializationSettings", 0x1B45A0, 0x130, 0x158),
]


def fnv64(d):
    h = 0xCBF29CE484222325
    for b in d:
        h = ((h ^ b) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return h


def edits(rom):
    """[(Datei, Dateilaenge, Lage, alt, neu)], alles am Dump geprueft."""
    out = []
    with open(os.path.join(rom, ASSETS), "rb") as f:
        d = f.read()
    for name, obj, size, rate in SETTINGS:
        # Der Name steht als Text (Laenge, Zeichen) bei 0x1c.
        text = struct.pack("<I", len(name)) + name
        ok = d[obj + 0x1C:obj + 0x1C + len(text)] == text
        for o, a, b in ((size, (255, 262144, 512), (255, 262144, 1024)), (rate, (48000, 4), (48000, 2))):
            old = struct.pack("<%dI" % len(a), *a)
            if not ok or d[obj + o:obj + o + len(old)] != old:
                sys.exit("Die Einstellungen %s sehen anders aus, nichts geschrieben" % name.decode())
            out.append((ASSETS, len(d), obj + o, old, struct.pack("<%dI" % len(b), *b)))
    return out


def main():
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    rom, old, out = sys.argv[1:]
    if os.path.abspath(old) == os.path.abspath(out):
        sys.exit("Das neue Pack braucht einen anderen Namen")
    items = []  # Pfad, Dateilaenge, Lage, Laenge, Pruefwert, Lage im Pack, neue Bytes
    with open(old, "rb") as f:
        head = f.read(HEADER)
        if head[:8] != b"O2NROVL1" or struct.unpack_from("<I", head, 12)[0] != ENTRY:
            sys.exit("%s ist kein movies.pack" % old)
        for _ in range(struct.unpack_from("<I", head, 8)[0]):
            e = f.read(ENTRY)
            length, off, n, pos, check = struct.unpack_from("<5Q", e, 256)
            items.append([e[:256].rstrip(b"\0").decode(), length, off, n, check, pos, None])
        before = len(items)
        for rel, length, at, was, new in edits(rom):
            hit = [e for e in items if e[0] == rel and e[2] < at + len(was) and at < e[2] + e[3]]
            if not hit:
                items.append([rel, length, at, len(new), fnv64(was[:4096]), 0, new])
                continue
            e = hit[0]
            if len(hit) > 1 or at < e[2] or at + len(was) > e[2] + e[3]:
                sys.exit("Einstellung liegt halb in einem Bereich, nichts geschrieben")
            if e[6] is None:
                f.seek(e[5])
                e[6] = f.read(e[3])
            p = at - e[2]
            # Schon einmal geaendert ist in Ordnung.
            if e[6][p:p + len(was)] != was:
                print("Hinweis: %s bei 0x%x war im alten Pack schon geaendert" % (rel, at))
            e[6] = e[6][:p] + new + e[6][p + len(was):]
    items.sort(key=lambda e: (e[0].encode(), e[2]))
    for a, b in zip(items, items[1:]):
        if a[0] == b[0] and a[2] + a[3] > b[2]:
            sys.exit("Bereiche ueberlappen, nichts geschrieben")
    data = at = HEADER + ENTRY * len(items)
    total = data + sum(e[3] for e in items)
    if len(items) > MAX_RANGES or total >= 0xFFFF0000:
        sys.exit("Pack zu gross, nichts geschrieben")
    with open(old, "rb") as src, open(out + ".neu", "wb") as f:
        f.write(b"O2NROVL1" + struct.pack("<II", len(items), ENTRY))
        for p, length, off, n, check, _, _ in items:
            f.write((p.encode().ljust(0x100, b"\0") + struct.pack("<5Q", length, off, n, at, check)).ljust(ENTRY, b"\0"))
            at += n
        for _, _, _, n, _, pos, new in items:
            if new is not None:
                f.write(new)
                continue
            src.seek(pos)
            while n:
                d = src.read(min(n, 1 << 22))
                if not d:
                    sys.exit("Altes Pack ist abgeschnitten, nichts geschrieben")
                f.write(d)
                n -= len(d)
    if os.path.getsize(out + ".neu") != total:
        sys.exit("Laenge des neuen Packs falsch, nichts geschrieben")
    os.replace(out + ".neu", out)
    print("ok: %d Bereiche (vorher %d), %.1f MiB, %s" % (len(items), before, total / 1048576, out))


if __name__ == "__main__":
    main()
