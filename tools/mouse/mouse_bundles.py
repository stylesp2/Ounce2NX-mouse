#!/usr/bin/env python3
"""Ergaenzt movies.pack um die Asset-Pakete (.bundle), die das Spiel laut
last.log laedt, mit kleineren Texturen. Der Dump wird nur gelesen.
Grosse Texturen mit einer Stufe bekommen eine zweite in halber Groesse, die ans
Ende der Bilddaten kommt; das Spiel laedt wegen seiner Stufengrenze nur sie.
Mit --astc werden die halben Stufen als ASTC 6x6 gespeichert: weniger als die
Haelfte des Speichers von BC3, sichtbar gleich gut.
Aufruf: mouse_bundles.py [--astc] <romfs> <last.log> <movies.pack>
Neben mouse_textures.py und bundle_check.py; mehrfach aufrufbar."""
import collections
import concurrent.futures as cf
import gc
import os
import re
import shutil
import struct
import sys
import tempfile

import lz4.block
import UnityPy

import bundle_check as B
import mouse_textures as T

MIB = 1 << 20
CHUNK = 0x20000
T.HALF = 512          # auch kleinere Animationen; 1024: nur die grossen
MAX_RANGES = 4096     # O2N_ROVL_MAX


def cab(p):
    return os.path.basename(p or "")


def scan(path):
    """(Texturen, auf die Sprites zeigen, ob es etwas zu tun gibt)"""
    gc.collect()
    used, todo = set(), 0
    for o in UnityPy.load(path).objects:
        k = o.type.name
        if k in ("Sprite", "SpriteAtlas"):
            names = [cab(getattr(e, "path", "") or getattr(e, "name", "")) for e in o.assets_file.externals]
            used |= T.refs(o.read_typetree(), names, cab(o.assets_file.name))
        elif k == "Texture2D":
            todo += 1
    return used, todo


def pack_block(raw, fl):
    c = lz4.block.compress(raw, mode="high_compression", compression=9, store_size=False)
    return (raw, fl & ~63) if len(c) >= len(raw) else (c, fl & ~63 | 3)


def convert(path, used, out, astc=False):
    gc.collect()
    with open(path, "rb") as f:
        whole = f.read()
    a = B.archive(whole)
    data, nodes = a.pop("data"), a["nodes"]
    if len(nodes) != 2 or not nodes[1][3].endswith(".resS") or nodes[0][0] != 0 \
            or nodes[1][0] != nodes[0][1] or nodes[1][0] + nodes[1][1] != len(data) \
            or a["flags"] != 0x243 or any(b[0] != CHUNK for b in a["blocks"][:-1]):
        return path, "anderer Aufbau", None
    head, name = nodes[0][1], cab(nodes[0][3])
    ser, res = bytearray(data[:head]), memoryview(data)[head:]
    base = cab(nodes[1][3])[:-5]
    why, done, extents, tail, half = collections.Counter(), [], [], bytearray(), [0, 0]
    with tempfile.TemporaryDirectory() as tmp:
        plain = os.path.join(tmp, "resS")
        with open(plain, "wb") as f:
            f.write(res)
        end = nodes[1][1]
        for o in UnityPy.load(path).objects:
            k = o.type.name
            if k not in ("Texture2D", "Cubemap"):
                continue
            t = o.read_typetree()
            sd = t.get("m_StreamData") or {}
            if not sd.get("size") or cab(sd.get("path")) != base + ".resS":
                why["ohne Bilddaten"] += 1
                continue
            off, size = sd["offset"], sd["size"]
            span = [off, off + size, False]
            extents.append(span)
            if k != "Texture2D":
                continue
            w, h, fmt, mips = t["m_Width"], t["m_Height"], t["m_TextureFormat"], t["m_MipCount"]
            blob = bytes(t.get("m_PlatformBlob") or b"")
            single = (mips == 1 and fmt in (10, 12, 48) and max(w, h) >= T.HALF and min(w, h) >= 256
                      and w % 8 == h % 8 == 0 and not t.get("m_IsReadable")
                      and size == t["m_CompleteImageSize"] and T.layout(w, h, fmt, 1) == (blob, size)
                      and T.level(w, h, fmt)[0] % 16 == T.level(w // 2, h // 2, fmt)[0] % 16 == 0)
            if single:
                to = 50 if astc and fmt in (12, 48) else fmt
                nb, ns = T.layout(w, h, to, 2)
                lead = T.layout(w, h, to, 1)[1]
                _, _, new = T.job_half(plain, off, size, w, h, fmt, t.get("m_ColorSpace") == 1, 0, to)
                if ns != lead + len(new):
                    why["Laenge der halben Stufe"] += 1
                    continue
                pos = -(-(end + len(tail)) // 512) * 512
                fields = dict(m_MipCount=2, m_CompleteImageSize=ns, m_PlatformBlob=nb, m_IgnoreMipmapLimit=False,
                              m_TextureFormat=to)
                # Die volle Stufe wird nie gelesen, sie liegt nur rechnerisch davor.
                if pos < lead:
                    why["kein Platz fuer die halbe Stufe"] += 1
                    continue
                stream, after = dict(offset=pos - lead, size=ns), len(new)
                half[0] += T.layout(w // 2, h // 2, fmt, 1)[1]
                half[1] += len(new)
            else:
                p = T.plan(dict(t, m_StreamData=dict(sd, path=base + ".resS")), k, base)
                if isinstance(p, str) or p[2] or mips < 2:
                    why[p if isinstance(p, str) else "andere"] += 1
                    continue
                if (name, o.path_id) in used:
                    why["mit Stufen, von einem Sprite benutzt"] += 1
                    continue
                fields, stream, _, _, after = p
                new = None
            raw = bytes(o.get_raw_data())
            at = o.byte_start
            if data[at:at + len(raw)] != raw or at + len(raw) > head:
                if data[:head].count(raw) != 1:
                    why["Lage unklar"] += 1
                    continue
                at = data.index(raw)
            if bytes(o.save_typetree(t)) != raw:
                why["nicht unveraendert zurueckschreibbar"] += 1
                continue
            if "m_PlatformBlob" in fields and isinstance(t["m_PlatformBlob"], list):
                fields["m_PlatformBlob"] = list(fields["m_PlatformBlob"])
            t.update(fields)
            t["m_StreamData"] = dict(sd, **stream)
            neu = bytes(o.save_typetree(t))
            if len(neu) != len(raw):
                why["Laenge aendert sich"] += 1
                continue
            ser[at:at + len(raw)] = neu
            if new is not None:
                tail += bytes(pos - end - len(tail)) + new
                span[2] = True
            done.append((size if mips == 1 else size, after, mips == 1))
    if not done:
        return path, "nichts zu tun", None
    full = bytearray(data)
    full[:head] = ser
    keep = sorted((x, y) for x, y, gone in extents if not gone)
    for x, y, gone in extents:
        if gone and not any(p < y and x < q for p, q in keep):
            full[head + x:head + y] = bytes(y - x)
    full += tail
    # Bloecke: unveraenderte bleiben, wie sie sind.
    p, blocks, body, old = a["start"], [], [], a["blocks"]
    for i in range(-(-len(full) // CHUNK)):
        raw = bytes(full[i * CHUNK:(i + 1) * CHUNK])
        fl = old[min(i, len(old) - 1)][2]
        if i < len(old):
            us, cs, ofl = old[i]
            src = whole[p:p + cs]
            p += cs
            if us == len(raw) and data[i * CHUNK:i * CHUNK + us] == raw:
                blocks.append((us, cs, ofl))
                body.append(src)
                continue
        c, fl = pack_block(raw, fl)
        blocks.append((len(raw), len(c), fl))
        body.append(c)
    info = a["hash"] + struct.pack(">i", len(blocks)) + b"".join(struct.pack(">IIH", *b) for b in blocks)
    info += struct.pack(">i", 2)
    for off, length, fl, nm in (nodes[0], (head, len(full) - head) + nodes[1][2:]):
        info += struct.pack(">qqI", off, length, fl) + nm.encode() + b"\0"
    ci = lz4.block.compress(info, mode="high_compression", compression=9, store_size=False)
    q = 0
    for _ in range(1):
        _, q = B.cstr(whole, 0)
        _, q = B.cstr(whole, q + 4)
        _, q = B.cstr(whole, q)
    new = whole[:q] + struct.pack(">qIII", len(whole), len(ci), len(info), a["flags"])
    new = new.ljust(-(-len(new) // 16) * 16, b"\0") + ci
    new = new.ljust(-(-len(new) // 16) * 16, b"\0") + b"".join(body)
    if len(new) > len(whole):
        return path, "neues Paket waere groesser", None
    b = B.archive(new.ljust(len(whole), b"\0"))
    if b["data"] != bytes(full) or b["nodes"][1][1] != len(full) - head:
        return path, "Probe nach dem Packen falsch", None
    with open(out, "wb") as f:
        f.write(new)
    return path, None, dict(length=len(whole), new=len(new), check=T.fnv64(whole[:min(4096, len(new))]),
                            before=sum(d[0] for d in done), after=sum(d[1] for d in done),
                            n=len(done), why=why, half=half)


def read_pack(path):
    with open(path, "rb") as f:
        head = f.read(16)
        if head[:8] != b"O2NROVL1":
            sys.exit("%s ist kein movies.pack" % path)
        out = []
        for _ in range(struct.unpack_from("<I", head, 8)[0]):
            e = f.read(T.ENTRY)
            out.append([e[:256].rstrip(b"\0").decode()] + list(struct.unpack_from("<5Q", e, 256)))
    return out  # Pfad, Dateigroesse, Lage, Laenge, Lage im Pack, Pruefwert


def main():
    astc = "--astc" in sys.argv
    sys.argv = [x for x in sys.argv if x != "--astc"]
    if len(sys.argv) < 4:
        sys.exit("Aufruf: mouse_bundles.py romfs log [log ...] movies.pack")
    rom, logs, pack = sys.argv[1], sys.argv[2:-1], sys.argv[-1]
    old = read_pack(pack)
    names = [e[0] for e in old if e[0].endswith(".bundle")]  # was schon drin ist, bleibt dabei
    print("%d Pakete waren schon im Pack" % len(names))
    for l in (l for log in logs for l in open(log, errors="replace")):
        m = re.search(r"romfs: first read of (Data/.+?\.bundle): 0x", l)
        if m and m[1] not in names:
            names.append(m[1])
    entries = [e for e in old if not e[0].endswith(".bundle")]
    print("%d Pakete zusammen; das Pack hat %d Bereiche fuer andere Dateien" % (len(names), len(entries)))
    if not names:
        sys.exit("keine Pakete im Log, nichts geaendert")
    cpu = max(1, min(4, (os.cpu_count() or 2) - 2))
    work = tempfile.mkdtemp(prefix="pakete-", dir=os.path.dirname(os.path.abspath(pack)))
    try:
        with cf.ProcessPoolExecutor(cpu) as ex:
            used, todo = set(), []
            for n, (name, r) in enumerate(zip(names, ex.map(scan, [os.path.join(rom, x) for x in names]))):
                used |= r[0]
                if r[1]:
                    todo.append(name)
                print("... %d von %d gelesen" % (n + 1, len(names)), file=sys.stderr, end="\r", flush=True)
            print(file=sys.stderr)
            todo.sort(key=lambda x: -os.path.getsize(os.path.join(rom, x)))
            futs = {ex.submit(convert, os.path.join(rom, x), used, os.path.join(work, str(i)), astc): (x, i)
                    for i, x in enumerate(todo)}
            got, bad, why = [], collections.Counter(), collections.Counter()
            for n, fu in enumerate(cf.as_completed(futs)):
                x, i = futs[fu]
                _, err, r = fu.result()
                print("... %d von %d umgewandelt" % (n + 1, len(todo)), file=sys.stderr, end="\r", flush=True)
                if err:
                    bad[err] += 1
                    continue
                why += r["why"]
                got.append((x, os.path.join(work, str(i)), r))
            print(file=sys.stderr)
        print("Pakete geaendert: %d, ausgelassen: %s" % (len(got), dict(bad)))
        print("Texturen unveraendert:", dict(why.most_common()))
        print("Texturen kleiner: %d, %.1f -> %.1f MiB" % (sum(g[2]["n"] for g in got), sum(
            g[2]["before"] for g in got) / MIB, sum(g[2]["after"] for g in got) / MIB))
        print("Halbe Stufen im bisherigen Format %.1f MiB, jetzt %.1f MiB" % tuple(
            sum(g[2]["half"][i] for g in got) / MIB for i in (0, 1)))
        for x, _, r in sorted(got, key=lambda g: g[2]["after"] - g[2]["before"])[:12]:
            print("   %6.1f -> %6.1f MiB  %s" % (r["before"] / MIB, r["after"] / MIB, os.path.basename(x)[:44]))
        if len(entries) + len(got) > MAX_RANGES:
            sys.exit("zu viele Bereiche, nichts geaendert")
        items = [(e[0], e[1], e[2], e[3], e[5], None, e[4]) for e in entries]
        items += [(x, r["length"], 0, r["new"], r["check"], f, 0) for x, f, r in got]
        items.sort(key=lambda e: (e[0].encode(), e[2]))
        total = T.HEADER + T.ENTRY * len(items) + sum(e[3] for e in items)
        if total >= 0xFFFF0000:
            sys.exit("das Pack waere groesser als 4 GiB, nichts geaendert")
        at = T.HEADER + T.ENTRY * len(items)
        with open(pack, "rb") as src, open(pack + ".neu", "wb") as f:
            f.write(b"O2NROVL1" + struct.pack("<II", len(items), T.ENTRY))
            for path, length, off, n, check, _, _ in items:
                f.write((path.encode().ljust(0x100, b"\0") + struct.pack(
                    "<5Q", length, off, n, at, check)).ljust(T.ENTRY, b"\0"))
                at += n
            for path, _, _, n, _, tmp, pos in items:
                if tmp:
                    with open(tmp, "rb") as g:
                        shutil.copyfileobj(g, f, 1 << 22)
                else:
                    src.seek(pos)
                    while n:
                        d = src.read(min(n, 1 << 22))
                        if not d:
                            sys.exit("Pack ist abgeschnitten, nichts geaendert")
                        f.write(d)
                        n -= len(d)
        if os.path.getsize(pack + ".neu") != total:
            sys.exit("Laenge des neuen Packs falsch, nichts geaendert")
        os.replace(pack + ".neu", pack)
        print("ok: %d Bereiche, %.1f MiB, %s" % (len(items), total / MIB, pack))
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
