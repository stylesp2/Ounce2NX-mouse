#!/usr/bin/env python3
"""Schreibt movies.pack mit kleineren Texturen. Der Dump wird nur gelesen; die
Runtime liefert dem Spiel an den geaenderten Stellen die Bytes aus dem Pack.
  - Texturen mit Stufen: Die groessten Stufen fallen weg (nur Beschreibung).
    Texturen, die ein Sprite benutzt, behalten sie.
  - Grosse Texturen mit einer Stufe: Sie bekommen eine zweite in halber Groesse.
    Die Beschreibung nennt weiter die volle Groesse, das Spiel laedt wegen
    seiner Stufengrenze nur die halbe; Sprites bleiben so an ihrem Platz.
  - Himmel (Cubemaps): eine Groesse kleiner.
  - Mit --astc: Grosse Texturen mit einer Stufe in BC3 oder ASTC 4x4 werden zu
    ASTC 6x6, weniger als die Haelfte des Speichers bei gleicher Groesse.
  - Mit --dazu <altes.pack>: Bereiche fuer andere Dateien (Videos, Pakete)
    kommen aus dem alten Pack dazu. Danach mouse_fonts.py neu laufen lassen.
Aufruf: mouse_textures.py <romfs> <movies.pack> [--astc] [--dazu <altes.pack>]
        [--nur-zaehlen]"""
import collections
import concurrent.futures as cf
import glob
import os
import re
import struct
import sys

import UnityPy

try:
    UnityPy.config.FALLBACK_UNITY_VERSION = "6000.3.13f1"
except AttributeError:
    pass
MIB = 1 << 20
SIDE = 512            # groesste Seite der Texturen mit Stufen
RANGES = 2000         # O2N_ROVL_MAX ist 4096
HALF = 1024           # ab dieser Seite bekommt eine Textur die halbe Stufe
HEADER, ENTRY = 0x10, 0x140
BLOCK = {1: (1, 1), 4: (4, 1), 10: (8, 4), 12: (16, 4), 48: (16, 4), 50: (16, 6)}
ASTC = {48: 4, 50: 6}   # Unity-Nummer: Kante der Bloecke


def fnv64(d):
    h = 0xCBF29CE484222325
    for b in d:
        h = (h ^ b) * 0x100000001B3 & (1 << 64) - 1
    return h


# --- Anordnung ----------------------------------------------------------------

def tile_h(rows):
    t = 4
    while t and rows <= 8 << (t - 1):
        t -= 1
    return t


def level(w, h, fmt):
    size, px = BLOCK[fmt]
    return max(1, (w + px - 1) // px) * size, max(1, (h + px - 1) // px)


def layout(w, h, fmt, mips):
    """(Beschreibung, Groesse) einer gekachelten Textur."""
    off, offs = 0, []
    for i in range(mips):
        wide, rows = level(max(1, w >> i), max(1, h >> i), fmt)
        t = tile_h(rows)
        offs.append(off)
        off += -(-rows // (8 << t)) * -(-wide // 64) * (512 << t)
    words = [2, 0x33, tile_h(level(w, h, fmt)[1]), 0x100C9]
    words += offs + [0] * (17 - mips) + [off] * 2
    return struct.pack("<23I", *words), off


def order(wide, rows):
    """Adressen der 16-Byte-Stuecke in Zeilenfolge (Switch 2)."""
    t = tile_h(rows)
    high, gx, out = 1 << t, -(-wide // 64), []
    for y in range(rows):
        base = (y // (8 * high)) * gx * high * 512 + (y % (8 * high)) // 8 * 512
        base += (y & 6) << 5 | (y & 1) << 4
        for x in range(0, wide, 16):
            a = base + (x // 64) * high * 512 + ((x & 32) << 3 | (x & 16) << 1)
            out.append(a ^ 96 if a & 96 in (32, 64) else a)
    return out


# --- Bilder -------------------------------------------------------------------

def shrink(bgra, w, h):
    from PIL import Image
    im = Image.frombytes("RGBA", (w, h), bgra, "raw", "BGRA")
    return im.resize((w // 2, h // 2), Image.BOX).tobytes()


def job_half(path, off, size, w, h, fmt, srgb, shift, to=None, full=False):
    """Die Stufe in halber Groesse, gekachelt; sie kommt nach off + shift.
    to: anderes Format der neuen Stufe; full: volle Groesse behalten."""
    import texture2ddecoder as D
    with open(path, "rb") as f:
        f.seek(off)
        data = f.read(size)
    wide, rows = level(w, h, fmt)
    lin = b"".join([data[a:a + 16] for a in order(wide, rows)])
    dec = {10: D.decode_bc1, 12: D.decode_bc3}.get(fmt)
    bgra = dec(lin, w, h) if dec else D.decode_astc(lin, w, h, 4, 4)
    if full:
        from PIL import Image
        rgba = Image.frombytes("RGBA", (w, h), bgra, "raw", "BGRA").tobytes()
    else:
        rgba, w, h = shrink(bgra, w, h), w // 2, h // 2
    fmt = to or fmt
    if fmt in ASTC:
        import astc_encoder as A
        cfg = A.ASTCConfig(A.ASTCProfile.LDR_SRGB if srgb else A.ASTCProfile.LDR,
                           ASTC[fmt], ASTC[fmt], 1, 60.0)
        img = A.ASTCImage(A.ASTCType.U8, w, h, 1, rgba)
        new = A.ASTCContext(cfg).compress(img, A.ASTCSwizzle.from_str("RGBA"))
    else:
        import etcpak
        new = (etcpak.compress_bc1 if fmt == 10 else etcpak.compress_bc3)(rgba, w, h)
    wide, rows = level(w, h, fmt)
    if len(new) != wide * rows:
        raise ValueError("Laenge der neuen Stufe")
    out = bytearray(layout(w, h, fmt, 1)[1])
    for i, a in enumerate(order(wide, rows)):
        out[a:a + 16] = new[16 * i:16 * i + 16]
    return off + shift, size - shift, bytes(out)


def job_cube(path, off, size, w, mips):
    """BC1 ohne Kacheln, sechs Seiten hintereinander."""
    with open(path, "rb") as f:
        f.seek(off)
        data = f.read(size)
    face = size // 6
    if mips > 1:
        top = w // 4 * (w // 4) * 8
        return off, size, b"".join(data[k * face + top:(k + 1) * face] for k in range(6))
    import etcpak
    import texture2ddecoder as D
    return off, size, b"".join(etcpak.compress_bc1(
        shrink(D.decode_bc1(data[k * face:(k + 1) * face], w, w), w, w), w // 2, w // 2)
        for k in range(6))


# --- Durchsicht ---------------------------------------------------------------

def pow2(n):
    return n > 0 and n & (n - 1) == 0


def refs(t, names, base):
    """Texturen, auf die ein Sprite oder Atlas zeigt."""
    def add(p):
        if isinstance(p, dict) and p.get("m_PathID"):
            i = p.get("m_FileID", 0)
            out.add((base if not i else names[i - 1] if i <= len(names) else "?", p["m_PathID"]))
    out = set()
    parts = [t.get("m_RD") or {}]
    for kv in t.get("m_RenderDataMap") or []:
        v = kv[1] if isinstance(kv, (tuple, list)) else kv.get("second", {})
        parts.append(v or {})
    for p in parts:
        add(p.get("texture"))
        add(p.get("alphaTexture"))
        for s in p.get("secondaryTextures") or []:
            add(s.get("texture") if isinstance(s, dict) else None)
    return out


def plan(t, kind, base, astc=False):
    """(neue Felder, Auftrag, alte Groesse, neue Groesse) oder ein Grund, warum nicht."""
    sd = t.get("m_StreamData") or {}
    w, h, fmt, mips = t["m_Width"], t["m_Height"], t["m_TextureFormat"], t["m_MipCount"]
    size, off = sd.get("size", 0), sd.get("offset", 0)
    res = sd.get("path", "")
    if not size or res != base + ".resS":
        return "keine Daten in der .resS"
    if t.get("m_IsReadable") or fmt not in BLOCK or fmt == 50:
        return "lesbar oder anderes Format"
    old, blob = t["m_CompleteImageSize"], bytes(t.get("m_PlatformBlob") or b"")
    if kind == "Cubemap":
        face = sum(max(1, w >> i + 2) ** 2 * 8 for i in range(mips))
        if fmt != 10 or w < 2048 or w != h or blob or old != face or size != 6 * face:
            return "Cubemap klein oder anders aufgebaut"
        n = mips - 1 if mips > 1 else 1
        new = sum(max(1, w >> i + 3) ** 2 * 8 for i in range(n))
        return (dict(m_Width=w // 2, m_Height=h // 2, m_MipCount=n, m_CompleteImageSize=new),
                dict(offset=off, size=6 * new), (job_cube, off, size, w, mips), size, 6 * new)
    if size != old or layout(w, h, fmt, mips) != (blob, size):
        return "Beschreibung passt nicht"
    if mips > 1:
        if not pow2(w) or not pow2(h):
            return "krumme Groesse mit Stufen"
        k = 0
        while max(w, h) >> k > SIDE and k + 1 < mips and min(w, h) >> k + 1 >= 4:
            k += 1
        if not k or t.get("m_IgnoreMipmapLimit"):
            return "schon klein genug"
        start = struct.unpack_from("<I", blob, 16 + 4 * k)[0]
        nb, ns = layout(w >> k, h >> k, fmt, mips - k)
        shifted = [struct.unpack_from("<I", blob, 16 + 4 * i)[0] - start for i in range(k, mips)]
        if ns != size - start or list(struct.unpack_from("<%dI" % (mips - k), nb, 16)) != shifted:
            return "Stufen passen nicht"
        return (dict(m_Width=w >> k, m_Height=h >> k, m_MipCount=mips - k, m_CompleteImageSize=ns,
                     m_PlatformBlob=nb), dict(offset=off + start, size=ns), None, size, ns)
    if (fmt in (10, 12, 48) and max(w, h) >= HALF and min(w, h) >= 256 and w % 8 == h % 8 == 0
            and level(w, h, fmt)[0] % 16 == level(w // 2, h // 2, fmt)[0] % 16 == 0):
        to = 50 if astc and fmt in (12, 48) else fmt
        nb, ns = layout(w, h, to, 2)
        lead, half = layout(w, h, to, 1)[1], layout(w // 2, h // 2, to, 1)[1]
        # Die volle Stufe wird nie gelesen: Der Anfang darf vor der Textur liegen.
        shift = max(0, lead - off)
        if ns != lead + half or shift + half > size or off + shift - lead < 0:
            return "kein Platz fuer die halbe Stufe"
        return (dict(m_MipCount=2, m_CompleteImageSize=ns, m_PlatformBlob=nb,
                     m_IgnoreMipmapLimit=False, m_TextureFormat=to),
                dict(offset=off + shift - lead, size=ns),
                (job_half, off, size, w, h, fmt, t.get("m_ColorSpace") == 1, shift, to), size, half)
    if astc and fmt in (12, 48) and min(w, h) >= 64 and w * h >= 65536:
        nb, ns = layout(w, h, 50, 1)
        if ns < size:
            return (dict(m_CompleteImageSize=ns, m_PlatformBlob=nb, m_TextureFormat=50),
                    dict(offset=off, size=ns),
                    (job_half, off, size, w, h, fmt, t.get("m_ColorSpace") == 1, 0, 50, True), size, ns)
    return "eine Stufe, bleibt"


def scan(path, astc=False):
    base = os.path.basename(path)
    with open(path, "rb") as f:
        whole = f.read()
    used, found, why, extents = set(), [], collections.Counter(), []
    for o in UnityPy.load(path).objects:
        kind = o.type.name
        if kind not in ("Sprite", "SpriteAtlas", "Texture2D", "Cubemap"):
            continue
        t = o.read_typetree()
        if kind.startswith("Sprite"):
            names = [os.path.basename(getattr(e, "path", "") or getattr(e, "name", ""))
                     for e in o.assets_file.externals]
            used |= refs(t, names, base)
            continue
        sd = t.get("m_StreamData") or {}
        if sd.get("size"):
            extents.append((sd["offset"], sd["offset"] + sd["size"], o.path_id))
        p = plan(t, kind, base, astc)
        if isinstance(p, str):
            why[p] += 1
            continue
        fields, stream, job, before, after = p
        raw = bytes(o.get_raw_data())
        at = o.byte_start
        if whole[at:at + len(raw)] != raw:
            if whole.count(raw) != 1:
                why["Lage unklar"] += 1
                continue
            at = whole.index(raw)
        if bytes(o.save_typetree(t)) != raw:
            why["nicht unveraendert zurueckschreibbar"] += 1
            continue
        if "m_PlatformBlob" in fields and isinstance(t["m_PlatformBlob"], list):
            fields["m_PlatformBlob"] = list(fields["m_PlatformBlob"])
        t.update(fields)
        t["m_StreamData"] = dict(sd, **stream)
        new = bytes(o.save_typetree(t))
        if len(new) != len(raw):
            why["Laenge aendert sich"] += 1
            continue
        d = [i for i in range(len(raw)) if raw[i] != new[i]]
        lo, hi = d[0] & ~3, (d[-1] | 3) + 1
        found.append(dict(id=o.path_id, at=at + lo, old=raw[lo:hi], new=new[lo:hi], job=job,
                          before=before, after=after, kind=kind, mips=t["m_MipCount"],
                          name=str(t.get("m_Name", ""))))
    return base, len(whole), used, found, why, extents


def main():
    args, extra = sys.argv[1:], None
    dry, astc = "--nur-zaehlen" in args, "--astc" in args
    args = [a for a in args if a not in ("--nur-zaehlen", "--astc")]
    if "--dazu" in args:
        i = args.index("--dazu")
        extra = args[i + 1]
        del args[i:i + 2]
    if len(args) != 2:
        sys.exit(__doc__)
    rom, out = args
    if extra and os.path.abspath(extra) == os.path.abspath(out):
        sys.exit("Das neue Pack braucht einen anderen Namen")
    files = glob.glob(os.path.join(rom, "Data", "sharedassets*.assets"))
    files.sort(key=lambda f: int(re.search(r"(\d+)\.assets", f)[1]))
    files += [os.path.join(rom, "Data", f) for f in ("resources.assets", "globalgamemanagers.assets")]
    cpu = max(1, min(8, (os.cpu_count() or 2) - 2))
    used, res, why = set(), [], collections.Counter()
    with cf.ProcessPoolExecutor(min(cpu, 4)) as ex:
        for n, r in enumerate(ex.map(scan, files, [astc] * len(files))):
            print("... %d von %d gelesen" % (n + 1, len(files)), file=sys.stderr, end="\r", flush=True)
            used |= r[2]
            why += r[4]
            res.append(r)
    print(file=sys.stderr)
    pieces, jobs, stat, big = [], [], collections.defaultdict(lambda: [0, 0, 0]), []
    for base, length, _, found, _, extents in res:
        rel = "Data/" + base
        path = os.path.join(rom, "Data", base)
        for t in found:
            if (base, t["id"]) in used and not (t["job"] and t["job"][0] is job_half):
                why["von einem Sprite benutzt"] += 1
                continue
            if t["job"]:
                off, size = t["job"][1], t["job"][2]
                if any(a < off + size and off < b and i != t["id"] for a, b, i in extents):
                    why["Daten mehrfach benutzt"] += 1
                    continue
                jobs.append((t["job"][0], (path + ".resS",) + t["job"][1:], rel + ".resS"))
                big.append("%s %s" % (base, t["name"][:50]))
            for k in ("alle", base):
                key = (k, t["kind"], "volle Groesse" if t["job"] and len(t["job"]) > 9 else
                       "halbe Stufe" if t["job"] and t["job"][0] is job_half else
                       "neu kodiert" if t["job"] else "nur Stufen")
                stat[key][0] += 1
                stat[key][1] += t["before"]
                stat[key][2] += t["after"]
            pieces.append([rel, length, path, t["at"], t["at"] + len(t["old"]), [t]])
    print("Unveraendert:", dict(why.most_common()))
    for k, (n, a, b) in sorted(stat.items(), key=lambda x: (x[0][0] != "alle", -x[1][1]))[:16]:
        print("%-24s %-9s %-13s %5d Texturen %7.1f -> %6.1f MiB" % (k + (n, a / MIB, b / MIB)))
    print("Neu kodiert:", len(big))
    for b in big[:12]:
        print("   ", b)
    pieces.sort(key=lambda p: (p[0].encode(), p[3]))
    while len(pieces) + len(jobs) > RANGES:
        gaps = [(pieces[i + 1][3] - pieces[i][4], i) for i in range(len(pieces) - 1)
                if pieces[i][0] == pieces[i + 1][0]]
        if not gaps:
            sys.exit("zu viele Bereiche, nichts geschrieben")
        # viele kleine Luecken auf einmal schliessen
        need = len(pieces) + len(jobs) - RANGES
        close = {i for _, i in sorted(gaps)[:need]}
        merged = []
        for i, p in enumerate(pieces):
            if merged and i - 1 in close:
                merged[-1][4] = p[4]
                merged[-1][5] += p[5]
            else:
                merged.append(p)
        pieces = merged
    print("%d Bereiche in den Beschreibungen (%.1f MiB), %d mit Bildern" % (
        len(pieces), sum(p[4] - p[3] for p in pieces) / MIB, len(jobs)))
    if len({(j[1][0], j[1][1]) for j in jobs}) != len(jobs):
        sys.exit("doppelte Auftraege, nichts geschrieben")
    if dry:
        print("ENDE (nur gezaehlt)")
        return
    ranges = []
    for rel, length, path, lo, hi, ts in pieces:
        with open(path, "rb") as f:
            f.seek(lo)
            old = f.read(hi - lo)
        new = bytearray(old)
        for t in ts:
            a = t["at"] - lo
            if old[a:a + len(t["old"])] != t["old"]:
                sys.exit("Stelle in %s passt nicht, nichts geschrieben" % rel)
            new[a:a + len(t["old"])] = t["new"]
        ranges.append((rel, length, lo, bytes(new), fnv64(old[:4096])))
    with cf.ProcessPoolExecutor(cpu) as ex:
        futs = [(rel, a[0], ex.submit(fn, *a)) for fn, a, rel in jobs]
        for n, (rel, path, fu) in enumerate(futs):
            off, size, new = fu.result()
            print("... %d von %d kodiert" % (n + 1, len(futs)), file=sys.stderr, end="\r", flush=True)
            if len(new) > size:
                sys.exit("neue Daten zu gross, nichts geschrieben")
            with open(path, "rb") as f:
                f.seek(off)
                check = fnv64(f.read(min(4096, len(new))))
            ranges.append((rel, os.path.getsize(path), off, new, check))
    print(file=sys.stderr)
    ranges.sort(key=lambda r: (r[0].encode(), r[2]))
    for a, b in zip(ranges, ranges[1:]):
        if a[0] == b[0] and a[2] + len(a[3]) > b[2]:
            sys.exit("Bereiche ueberlappen, nichts geschrieben")
    items = [(r, None) for r in ranges]
    if extra:
        own = {"Data/" + os.path.basename(f) + e for f in files for e in ("", ".resS")}
        left = collections.Counter()
        with open(extra, "rb") as f:
            head = f.read(HEADER)
            if head[:8] != b"O2NROVL1":
                sys.exit("%s ist kein movies.pack" % extra)
            for _ in range(struct.unpack_from("<I", head, 8)[0]):
                e = f.read(ENTRY)
                rel = e[:256].rstrip(b"\0").decode()
                length, off, n, pos, check = struct.unpack_from("<5Q", e, 256)
                if rel in own:
                    left[rel.replace(".resS", "")] += 1
                else:
                    items.append(((rel, length, off, None, check), (pos, n)))
        print("Aus dem alten Pack uebernommen: %d Bereiche, ersetzt: %d" % (
            len(items) - len(ranges), sum(left.values())))
        items.sort(key=lambda i: (i[0][0].encode(), i[0][2]))
    data = HEADER + ENTRY * len(items)
    total = data + sum(i[1][1] if i[1] else len(i[0][3]) for i in items)
    if len(items) > 4096 or total >= 0xFFFF0000:
        sys.exit("Pack zu gross, nichts geschrieben")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    src = open(extra, "rb") if extra else None
    with open(out + ".neu", "wb") as f:
        f.write(b"O2NROVL1" + struct.pack("<II", len(items), ENTRY))
        for (rel, length, off, new, check), old in items:
            n = old[1] if old else len(new)
            f.write((rel.encode().ljust(0x100, b"\0") + struct.pack(
                "<5Q", length, off, n, data, check)).ljust(ENTRY, b"\0"))
            data += n
        for r, old in items:
            if not old:
                f.write(r[3])
                continue
            src.seek(old[0])
            n = old[1]
            while n:
                d = src.read(min(n, 1 << 22))
                if not d:
                    sys.exit("Altes Pack ist abgeschnitten")
                f.write(d)
                n -= len(d)
    if os.path.getsize(out + ".neu") != total:
        sys.exit("Laenge des neuen Packs falsch")
    os.replace(out + ".neu", out)
    print("ok: %d Bereiche, %.1f MiB, %s" % (len(items), total / MIB, out))


if __name__ == "__main__":
    main()
