#!/usr/bin/env python3
"""
Читалка VPK — архивов Source, где лежат материалы и текстуры игры.

Текстур карты в самом BSP нет: во встроенном pakfile лежат в основном кубмапы,
а настоящие поверхности берутся из VPK игры (hl2_textures, content_cstrike,
garrysmod). Поэтому viewer открывает VPK на чтение и достаёт оттуда VMT/VTF.

Формат: <имя>_dir.vpk хранит дерево файлов и говорит, в каком архиве
<имя>_NNN.vpk и по какому смещению лежат данные. Мелочь бывает вшита прямо в
_dir (preload). Поддержаны версии 1 и 2 — этого хватает для всего, что есть в
GMod.
"""
import os
import struct


class VPK:
    def __init__(self, dir_path):
        self.dir_path = dir_path
        self.base = dir_path[:-len("_dir.vpk")] if dir_path.endswith("_dir.vpk") else dir_path[:-4]
        self.entries = {}      # "materials/x/y.vtf" -> (archive_index, offset, length, preload)
        self._read_dir()

    def _read_dir(self):
        with open(self.dir_path, "rb") as f:
            data = f.read()
        sig, ver, tree_size = struct.unpack_from("<III", data, 0)
        if sig != 0x55AA1234:
            raise ValueError("не VPK: %s" % self.dir_path)
        pos = 28 if ver == 2 else 12

        def cstr():
            nonlocal pos
            end = data.index(b"\0", pos)
            s = data[pos:end].decode("latin-1")
            pos = end + 1
            return s

        while True:
            ext = cstr()
            if not ext:
                break
            while True:
                path = cstr()
                if not path:
                    break
                while True:
                    name = cstr()
                    if not name:
                        break
                    (_crc, preload_len, arch_idx, entry_off, entry_len, _term) = \
                        struct.unpack_from("<IHHIIH", data, pos)
                    pos += 18
                    preload = data[pos:pos + preload_len]
                    pos += preload_len
                    full = ("%s/%s.%s" % (path, name, ext)) if path not in ("", " ") \
                        else "%s.%s" % (name, ext)
                    self.entries[full.lower()] = (arch_idx, entry_off, entry_len, preload)

    def read(self, path):
        """Байты файла или None. Путь как внутри игры: materials/....vtf"""
        e = self.entries.get(path.lower().replace("\\", "/"))
        if not e:
            return None
        arch_idx, off, ln, preload = e
        if ln == 0:
            return preload
        if arch_idx == 0x7FFF:                     # данные лежат в самом _dir
            with open(self.dir_path, "rb") as f:
                f.seek(off)
                return preload + f.read(ln)
        arch = "%s_%03d.vpk" % (self.base, arch_idx)
        if not os.path.exists(arch):
            return None
        with open(arch, "rb") as f:
            f.seek(off)
            return preload + f.read(ln)


class VPKSet:
    """Несколько VPK как одна файловая система: ищем по очереди."""

    def __init__(self, paths):
        self.packs = []
        for p in paths:
            try:
                self.packs.append(VPK(p))
            except Exception as e:
                print("[vpk] пропускаю %s: %r" % (p, e), flush=True)

    def read(self, path):
        for p in self.packs:
            b = p.read(path)
            if b is not None:
                return b
        return None

    def __len__(self):
        return sum(len(p.entries) for p in self.packs)
