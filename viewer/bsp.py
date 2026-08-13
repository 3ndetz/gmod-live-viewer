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
