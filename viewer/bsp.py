#!/usr/bin/env python3
"""
Парсер геометрии Source BSP -> треугольники мира для viewer.

Навмеш давал только ПОЛ (плоскую простыню без стен), поэтому карта во viewer
выглядела плоской. Здесь берём настоящую геометрию карты из BSP: вершины,
рёбра, фейсы — и отдаём треугольниками. Получаются стены, здания, эстакады,
то есть реальный 3D-мир.

Формат (Source v19-21): заголовок VBSP + 64 лампа (offset, length, version,
fourCC). Нужные лампы: VERTEXES(3), FACES(7), EDGES(12), SURFEDGES(13),
TEXINFO(6) — по флагам texinfo выкидываем небо/нерисуемое/триггеры, иначе
viewer завалит скайбоксом и невидимыми брашами.
"""
import struct

LUMP_TEXINFO = 6
LUMP_VERTEXES = 3
LUMP_FACES = 7
LUMP_EDGES = 12
LUMP_SURFEDGES = 13
LUMP_TEXDATA = 2
LUMP_TEXDATA_STRING_TABLE = 44
LUMP_TEXDATA_STRING_DATA = 43

SURF_SKY2D = 0x2
SURF_SKY = 0x4
SURF_NODRAW = 0x80
SURF_HINT = 0x100
SURF_SKIP = 0x200
SURF_TRIGGER = 0x40
SKIP_MASK = SURF_SKY2D | SURF_SKY | SURF_NODRAW | SURF_HINT | SURF_SKIP | SURF_TRIGGER


def _lumps(data):
    if data[:4] != b"VBSP":
        raise ValueError("не VBSP (магии нет)")
    version = struct.unpack_from("<i", data, 4)[0]
    out = []
    for i in range(64):
        off, ln, ver, _fcc = struct.unpack_from("<iii4s", data, 8 + i * 16)
        out.append((off, ln))
    return version, out


def materials(path):
    """Имена материалов карты в порядке texdata: 'brick/brickwall003a'."""
    with open(path, "rb") as f:
        data = f.read()
    _v, lumps = _lumps(data)

    off, ln = lumps[LUMP_TEXDATA_STRING_TABLE]
    table = struct.unpack_from("<%di" % (ln // 4), data, off) if ln else ()
    soff, sln = lumps[LUMP_TEXDATA_STRING_DATA]
    blob = data[soff:soff + sln]

    names = []
    for t in table:
        end = blob.find(b"\0", t)
        names.append(blob[t:end if end >= 0 else None].decode("latin-1"))

    off, ln = lumps[LUMP_TEXDATA]
    out = []
    for i in range(ln // 32):
        # dtexdata_t: reflectivity[3] float, nameStringTableID int, width,height,view_w,view_h
        sid = struct.unpack_from("<i", data, off + i * 32 + 12)[0]
        w, h = struct.unpack_from("<ii", data, off + i * 32 + 16)
        out.append((names[sid] if 0 <= sid < len(names) else "", w or 1, h or 1))
    return out


def world_geometry(path, max_tris=200000, min_area=64.0):
    """Геометрия с ТЕКСТУРНЫМИ КООРДИНАТАМИ и разбивкой по материалам.

    Возвращает (buf, groups, mats):
      buf    — float32 подряд: x,y,z,u,v на вершину
      groups — [(индекс материала, номер первой вершины, сколько вершин)]
      mats   — имена материалов

    UV считаются по textureVecs из texinfo: u = (dot(pos, vec0) + vec0.w) / ширину
    текстуры. Именно так их считает сам движок.
    """
    with open(path, "rb") as f:
        data = f.read()
    version, lumps = _lumps(data)
    mats = materials(path)

    off, ln = lumps[LUMP_VERTEXES]
    verts = [struct.unpack_from("<fff", data, off + i * 12) for i in range(ln // 12)]
    off, ln = lumps[LUMP_EDGES]
    edges = [struct.unpack_from("<HH", data, off + i * 4) for i in range(ln // 4)]
    off, ln = lumps[LUMP_SURFEDGES]
    surfedges = struct.unpack_from("<%di" % (ln // 4), data, off)

    off, ln = lumps[LUMP_TEXINFO]
    texinfo = []
    for i in range(ln // 72):
        b = off + i * 72
        tv = struct.unpack_from("<8f", data, b)          # textureVecs[2][4]
        flags, texdata = struct.unpack_from("<ii", data, b + 64)
        texinfo.append((tv, flags, texdata))

    off, ln = lumps[LUMP_FACES]
    per_mat = {}
    tris = 0
    for i in range(ln // 56):
        base = off + i * 56
        firstedge = struct.unpack_from("<i", data, base + 4)[0]
        numedges = struct.unpack_from("<h", data, base + 8)[0]
        ti = struct.unpack_from("<h", data, base + 10)[0]
        if numedges < 3 or not (0 <= ti < len(texinfo)):
            continue
        tv, flags, td = texinfo[ti]
        if flags & SKIP_MASK:
            continue

        poly = []
        for k in range(numedges):
            se = surfedges[firstedge + k]
            poly.append(verts[edges[se][0]] if se >= 0 else verts[edges[-se][1]])

        tw, th = (mats[td][1], mats[td][2]) if 0 <= td < len(mats) else (128, 128)

        def uv(p):
            u = (p[0] * tv[0] + p[1] * tv[1] + p[2] * tv[2] + tv[3]) / tw
            v = (p[0] * tv[4] + p[1] * tv[5] + p[2] * tv[6] + tv[7]) / th
            return u, v

        bucket = per_mat.setdefault(td, [])
        v0 = poly[0]
        for k in range(1, numedges - 1):
            v1, v2 = poly[k], poly[k + 1]
            ax, ay, az = v1[0] - v0[0], v1[1] - v0[1], v1[2] - v0[2]
            bx, by, bz = v2[0] - v0[0], v2[1] - v0[1], v2[2] - v0[2]
            cx, cy, cz = ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx
            if (cx * cx + cy * cy + cz * cz) < (min_area * min_area * 4):
                continue
            for p in (v0, v1, v2):
                u, v = uv(p)
                bucket.extend((p[0], p[1], p[2], u, v))
            tris += 1
            if tris >= max_tris:
                break
        if tris >= max_tris:
            break

    # склеиваем в один буфер, запоминая где чей материал
    out = bytearray()
    groups = []
    start = 0
    for td, vals in sorted(per_mat.items(), key=lambda kv: -len(kv[1])):
        n = len(vals) // 5
        if n == 0:
            continue
        out += struct.pack("<%df" % len(vals), *vals)
        groups.append((td, start, n))
        start += n
    return bytes(out), groups, [m[0] for m in mats], tris


def world_triangles(path, max_tris=200000, min_area=64.0):
    """Возвращает bytes: подряд float32 x,y,z на каждую вершину треугольника."""
    with open(path, "rb") as f:
        data = f.read()

    version, lumps = _lumps(data)

    off, ln = lumps[LUMP_VERTEXES]
    verts = [struct.unpack_from("<fff", data, off + i * 12) for i in range(ln // 12)]

    off, ln = lumps[LUMP_EDGES]
    edges = [struct.unpack_from("<HH", data, off + i * 4) for i in range(ln // 4)]

    off, ln = lumps[LUMP_SURFEDGES]
    surfedges = struct.unpack_from("<%di" % (ln // 4), data, off)

    off, ln = lumps[LUMP_TEXINFO]
    tex_flags = []
    for i in range(ln // 72):
        tex_flags.append(struct.unpack_from("<i", data, off + i * 72 + 64)[0])

    off, ln = lumps[LUMP_FACES]
    nfaces = ln // 56
    out = bytearray()
    tris = 0

    for i in range(nfaces):
        base = off + i * 56
        firstedge = struct.unpack_from("<i", data, base + 4)[0]
        numedges = struct.unpack_from("<h", data, base + 8)[0]
        texinfo = struct.unpack_from("<h", data, base + 10)[0]
        if numedges < 3:
            continue
        if 0 <= texinfo < len(tex_flags) and (tex_flags[texinfo] & SKIP_MASK):
            continue

        # собираем контур фейса по surfedges (знак задаёт направление ребра)
        poly = []
        for k in range(numedges):
            se = surfedges[firstedge + k]
            if se >= 0:
                poly.append(verts[edges[se][0]])
            else:
                poly.append(verts[edges[-se][1]])

        # веер треугольников от первой вершины
        v0 = poly[0]
        for k in range(1, numedges - 1):
            v1, v2 = poly[k], poly[k + 1]
            # выкидываем микрофейсы: их много, а на экране их не видно
            ax, ay, az = v1[0] - v0[0], v1[1] - v0[1], v1[2] - v0[2]
            bx, by, bz = v2[0] - v0[0], v2[1] - v0[1], v2[2] - v0[2]
            cx, cy, cz = ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx
            if (cx * cx + cy * cy + cz * cz) < (min_area * min_area * 4):
                continue
            out += struct.pack("<9f", v0[0], v0[1], v0[2], v1[0], v1[1], v1[2], v2[0], v2[1], v2[2])
            tris += 1
            if tris >= max_tris:
                return bytes(out), tris, nfaces, version

    return bytes(out), tris, nfaces, version


if __name__ == "__main__":
    import sys
    buf, tris, nfaces, ver = world_triangles(sys.argv[1])
    print("bsp v%d faces=%d tris=%d bytes=%d" % (ver, nfaces, tris, len(buf)))
