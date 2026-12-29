#!/usr/bin/env python3
"""Wandelt die Videos in den .resource-Dateien (mp4, H.264) in WebM mit VP9 um
und ergaenzt movies.pack darum. Der Dump wird nur gelesen.
Aufruf: mouse_videos.py <checkout> <romfs> <movies.pack> <Arbeitsordner> [BxH]
Fertige Videos bleiben im Arbeitsordner; ein zweiter Lauf nimmt sie wieder.
Neben video_check.py; mehrfach aufrufbar."""
import argparse
import mmap
import os
import shutil
import struct
import sys

import video_check as V

if len(sys.argv) not in (5, 6):
    sys.exit("Aufruf: mouse_videos.py checkout romfs movies.pack arbeitsordner [1280x720]")
sys.path.insert(0, os.path.join(os.path.abspath(sys.argv[1]), "tools", "host"))
import o2n_movies as M  # noqa: E402

MAX_RANGES, MIB = 4096, 1 << 20


def find(rom):
    out = []
    for base, _, names in sorted(os.walk(rom)):
        for name in sorted(names):
            p = os.path.join(base, name)
            if not name.endswith(".resource") or os.path.getsize(p) < 64:
                continue
            rel = os.path.relpath(p, rom).replace(os.sep, "/")
            with open(p, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
                q = d.find(b"ftyp")
                while q >= 0:
                    if q >= 4 and 8 <= struct.unpack(">I", d[q - 4:q])[0] <= 256:
                        _, size, dur, what = V.mp4(d, q - 4)
                        if what[:4] in ("avc1", "avc3"):
                            m = M.Movie("%s@%x" % (rel, q - 4), rel, len(d), q - 4, size)
                            m.dur = dur
                            out.append(m)
                    q = d.find(b"ftyp", q + 4)
    return out


def merge(pack, ranges):
    """Schreibt pack neu: die alten Bereiche, ohne die an gleicher Stelle, und ranges."""
    old = M.read_pack(pack)
    new = {(r["path"], r["offset"]) for r in ranges}
    items = [(r, None) for r in old if (r["path"], r["offset"]) not in new]
    items += [(dict(r, length=len(r["data"])), r["data"]) for r in ranges]
    items.sort(key=lambda e: (e[0]["path"].encode(), e[0]["offset"]))
    for (a, _), (b, _) in zip(items, items[1:]):
        if a["path"] == b["path"] and a["offset"] + a["length"] > b["offset"]:
            sys.exit("Bereiche ueberlappen in %s, nichts geaendert" % a["path"])
    total = M.HEADER + M.ENTRY * len(items) + sum(e[0]["length"] for e in items)
    if len(items) > MAX_RANGES or total >= 0xFFFF0000:
        sys.exit("das Pack wuerde zu gross, nichts geaendert")
    tmp, at = pack + ".neu", M.HEADER + M.ENTRY * len(items)
    with open(pack, "rb") as src, open(tmp, "wb") as f:
        f.write(M.MAGIC + struct.pack("<II", len(items), M.ENTRY))
        for r, _ in items:
            f.write((r["path"].encode().ljust(0x100, b"\0") + struct.pack(
                "<5Q", r["file_size"], r["offset"], r["length"], at, r["check"])).ljust(M.ENTRY, b"\0"))
            at += r["length"]
        for r, data in items:
            if data is not None:
                f.write(data)
                continue
            src.seek(r["at"])
            n = r["length"]
            while n:
                d = src.read(min(n, 1 << 22))
                if not d:
                    sys.exit("Pack ist abgeschnitten, nichts geaendert")
                f.write(d)
                n -= len(d)
    if os.path.getsize(tmp) != total:
        sys.exit("Laenge des neuen Packs falsch, nichts geaendert")
    os.replace(tmp, pack)
    print("ok: %d Bereiche (vorher %d), %.1f MiB, %s" % (len(items), len(old), total / MIB, pack))


def main():
    rom, pack, work = sys.argv[2:5]
    size = tuple(int(x) for x in (sys.argv[5] if len(sys.argv) > 5 else "1280x720").split("x"))
    M.read_pack(pack)
    if "libvpx-vp9" not in M.run([M.tool("ffmpeg"), "-hide_banner", "-encoders"]):
        sys.exit("ffmpeg kann hier kein VP9 schreiben (libvpx fehlt)")
    os.makedirs(work, exist_ok=True)
    if shutil.disk_usage(work).free < 2 << 30 or \
            shutil.disk_usage(os.path.dirname(os.path.abspath(pack))).free < os.path.getsize(pack) + (1 << 30):
        sys.exit("zu wenig freier Platz, nichts geaendert")
    movies = find(rom)
    print("%d Videos gefunden" % len(movies))
    if not movies:
        sys.exit("nichts geaendert")
    ranges = []
    for i, m in enumerate(movies):
        src, dst = os.path.join(work, "%d.mp4" % i), os.path.join(work, "%d-%dx%d.webm" % ((i,) + size))
        M.extract(rom, m, src)
        m.info = M.probe(src)
        v = m.info["video"]
        rate = min(4.0, 0.8 * m.size * 8 / 1e6 / max(m.dur, 1))
        for _ in range(4):
            a = argparse.Namespace(max=size, fps=30, max_rate=round(rate, 3), crf=30, speed=2, hwdec="none",
                                   remote=None, threads=max(2, min(16, os.cpu_count() or 2)))
            M.encode(a, m, src, dst, lambda n: print("... Video %d von %d, Bild %d     " % (
                i + 1, len(movies), n), file=sys.stderr, end="\r", flush=True))
            if os.path.getsize(dst) + 64 <= m.size:
                break
            rate *= 0.7
        r = M.build_range(rom, m, src, dst, work, 30)
        g = r["info"]["video"]
        print("%2d: %s %dx%d mit %.2f/s, %.1f MiB -> %s %dx%d mit %.2f/s, %.1f MiB; %.1f s, Ton: %d Spur(en)" % (
            i + 1, v["codec_name"], v["width"], v["height"], M.rate(v["r_frame_rate"]), m.size / MIB,
            g["codec_name"], g["width"], g["height"], M.rate(g["r_frame_rate"]), r["new"] / MIB,
            r["info"]["duration"], len(m.info["audio"])))
        ranges.append(r)
    merge(pack, ranges)


if __name__ == "__main__":
    try:
        main()
    except M.Error as e:
        sys.exit("Fehler, nichts geaendert: %s" % e)
