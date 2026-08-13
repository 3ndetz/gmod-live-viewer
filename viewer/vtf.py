#!/usr/bin/env python3
"""
Минимальный декодер VTF (текстуры Source) -> RGB.

Берём только то, что нужно вьюеру: самый крупный мип и распространённые
форматы — DXT1, DXT3, DXT5, BGR888, BGRA8888, RGB888. Остальное честно
возвращает None, и такой материал просто останется без текстуры.

Мипы в VTF идут от САМОГО МЕЛКОГО к крупному, а лица/срезы внутри мипа — по
порядку. Поэтому крупный мип лежит в конце файла, и до него надо досчитать
размеры всех предыдущих.
"""
import struct

IMAGE_FORMATS = {0: "RGBA8888", 2: "RGB888", 3: "BGR888", 12: "BGRA8888",
                 13: "DXT1", 14: "DXT3", 15: "DXT5", 24: "DXT1_ONEBITALPHA"}


def _blocks(w, h):
    return max(1, (w + 3) // 4) * max(1, (h + 3) // 4)


def _size(fmt, w, h):
    name = IMAGE_FORMATS.get(fmt)
    if name in ("DXT1", "DXT1_ONEBITALPHA"):
        return _blocks(w, h) * 8
    if name in ("DXT3", "DXT5"):
        return _blocks(w, h) * 16
    if name == "RGB888" or name == "BGR888":
        return w * h * 3
    if name in ("RGBA8888", "BGRA8888"):
        return w * h * 4
    return None


def _c565(v):
    return ((v >> 11) & 31) * 255 // 31, ((v >> 5) & 63) * 255 // 63, (v & 31) * 255 // 31


def _decode_dxt(data, w, h, dxt5):
    """DXT1/DXT5 -> RGB. Альфу игнорируем: вьюеру нужен цвет."""
    out = bytearray(w * h * 3)
    bw, bh = max(1, (w + 3) // 4), max(1, (h + 3) // 4)
    stride = 16 if dxt5 else 8
    for by in range(bh):
        for bx in range(bw):
            off = (by * bw + bx) * stride
            if off + stride > len(data):
                return bytes(out)
            color_off = off + 8 if dxt5 else off
            c0, c1, bits = struct.unpack_from("<HHI", data, color_off)
            r0, g0, b0 = _c565(c0)
            r1, g1, b1 = _c565(c1)
            if c0 > c1:
                pal = [(r0, g0, b0), (r1, g1, b1),
                       ((2 * r0 + r1) // 3, (2 * g0 + g1) // 3, (2 * b0 + b1) // 3),
                       ((r0 + 2 * r1) // 3, (g0 + 2 * g1) // 3, (b0 + 2 * b1) // 3)]
            else:
                pal = [(r0, g0, b0), (r1, g1, b1),
                       ((r0 + r1) // 2, (g0 + g1) // 2, (b0 + b1) // 2), (0, 0, 0)]
            for py in range(4):
                y = by * 4 + py
                if y >= h:
                    break
                for px in range(4):
                    x = bx * 4 + px
                    if x >= w:
                        break
                    c = pal[(bits >> (2 * (py * 4 + px))) & 3]
                    i = (y * w + x) * 3
                    out[i], out[i + 1], out[i + 2] = c
    return bytes(out)


def decode(raw):
    """VTF -> (width, height, RGB-байты) или None."""
    if len(raw) < 64 or raw[:4] != b"VTF\0":
        return None
    ver_major, ver_minor, header_size = struct.unpack_from("<III", raw, 4)
    width, height = struct.unpack_from("<HH", raw, 16)
    flags, frames, first_frame = struct.unpack_from("<IHH", raw, 20)
    fmt = struct.unpack_from("<i", raw, 52)[0]
    mip_count = raw[56]
    low_fmt = struct.unpack_from("<i", raw, 57)[0]
    low_w, low_h = raw[61], raw[62]

    if IMAGE_FORMATS.get(fmt) is None:
        return None

    pos = header_size
    low_size = _size(low_fmt, low_w, low_h) if low_fmt != -1 else 0
    pos += low_size or 0

    # мипы идут от мелкого к крупному; нужный нам — последний
    sizes = []
    for m in range(mip_count - 1, -1, -1):
        mw, mh = max(1, width >> m), max(1, height >> m)
        s = _size(fmt, mw, mh)
        if s is None:
            return None
        sizes.append((mw, mh, s))
    for mw, mh, s in sizes[:-1]:
        pos += s * max(1, frames)
    mw, mh, s = sizes[-1]
    data = raw[pos:pos + s]
    if len(data) < s:
        return None

    name = IMAGE_FORMATS[fmt]
    if name in ("DXT1", "DXT1_ONEBITALPHA"):
        return mw, mh, _decode_dxt(data, mw, mh, False)
    if name in ("DXT3", "DXT5"):
        return mw, mh, _decode_dxt(data, mw, mh, True)
    if name == "BGR888":
        out = bytearray(len(data))
        out[0::3], out[1::3], out[2::3] = data[2::3], data[1::3], data[0::3]
        return mw, mh, bytes(out)
    if name == "RGB888":
        return mw, mh, data
    if name in ("BGRA8888", "RGBA8888"):
        px = bytearray(mw * mh * 3)
        if name == "BGRA8888":
            px[0::3], px[1::3], px[2::3] = data[2::4], data[1::4], data[0::4]
        else:
            px[0::3], px[1::3], px[2::3] = data[0::4], data[1::4], data[2::4]
        return mw, mh, bytes(px)
    return None
