#!/usr/bin/env python3
"""HUD MAPS offline builder helpers (chay tren GitHub Actions, Linux).

Lenh:
  unzip-utf8 ZIP DEST          Giai nen zip luu ten UTF-8 thieu co UTF-8 (geojson_11Mar2026.zip).
  find-geojson ROOT            In thu muc co dung 34 thu muc con */province.geojson.
  checkpoint DB...             Gop WAL vao file SQLite chinh truoc khi upload.
  validate PROV_DIR LIST SIZES Kiem tra 34 tinh: ten khop danh sach, du map+places, khong nho bat thuong.
  zip-tiles TILES_DIR ZIP      Nen thu muc valhalla_tiles (goc 'valhalla_tiles/' trong ZIP).
  split FILE OUT_DIR SIZE      Cat FILE thanh PART_001.bin... moi phan SIZE byte; in so phan.
"""
import json
import os
import sqlite3
import sys
import zipfile
from pathlib import Path


def unzip_utf8(zip_path, dest):
    z = zipfile.ZipFile(zip_path)
    for info in z.infolist():
        name = info.filename
        if not (info.flag_bits & 0x800):
            try:
                name = name.encode("cp437").decode("utf-8")
            except UnicodeError:
                pass
        target = Path(dest, *[p for p in name.split("/") if p])
        if name.endswith("/"):
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(z.read(info))


def find_geojson(root):
    groups = {}
    for f in Path(root).rglob("province.geojson"):
        groups.setdefault(str(f.parent.parent), 0)
        groups[str(f.parent.parent)] += 1
    for base, count in groups.items():
        if count == 34:
            print(base)
            return
    sys.exit("Khong tim thay thu muc co du 34 */province.geojson")


def checkpoint(paths):
    for p in paths:
        con = sqlite3.connect(p)
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.close()


def validate(prov_dir, list_file, sizes_file):
    expected = [l.strip() for l in Path(list_file).read_text(encoding="utf-8").splitlines() if l.strip()]
    found = sorted(d.name for d in Path(prov_dir).iterdir() if d.is_dir())
    missing = sorted(set(expected) - set(found))
    extra = sorted(set(found) - set(expected))
    if missing or extra:
        sys.exit(f"Ten tinh khong khop. Thieu: {missing} | Thua: {extra}")
    old_sizes = {}
    if sizes_file and Path(sizes_file).is_file():
        old_sizes = json.loads(Path(sizes_file).read_text(encoding="utf-8") or "{}")
    for slug in expected:
        m = Path(prov_dir, slug, "map.mbtiles")
        p = Path(prov_dir, slug, "places.sqlite")
        if not m.is_file() or not p.is_file():
            sys.exit(f"Thieu map.mbtiles/places.sqlite: {slug}")
        if m.stat().st_size < 5 * 1024 * 1024:
            sys.exit(f"map.mbtiles qua nho: {slug}")
        old = old_sizes.get(slug)
        if old and m.stat().st_size < 0.7 * old:
            sys.exit(f"Goi moi {slug} nho hon 70% goi dang dung ({m.stat().st_size} < {old}). Dung upload.")
        con = sqlite3.connect(f"file:{m}?mode=ro", uri=True)
        ok = con.execute("PRAGMA quick_check").fetchone()[0]
        con.close()
        if ok != "ok":
            sys.exit(f"map.mbtiles hong: {slug}: {ok}")
    print(f"OK 34/34 tinh")


def zip_tiles(tiles_dir, zip_path):
    tiles_dir = Path(tiles_dir)
    count = 0
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as z:
        for f in sorted(tiles_dir.rglob("*")):
            if f.is_file():
                z.write(f, "valhalla_tiles/" + f.relative_to(tiles_dir).as_posix())
                count += 1
    print(count)


def split(path, out_dir, size):
    size = int(size)
    os.makedirs(out_dir, exist_ok=True)
    index = 0
    with open(path, "rb") as src:
        while True:
            chunk = src.read(size)
            if not chunk:
                break
            index += 1
            Path(out_dir, f"PART_{index:03d}.bin").write_bytes(chunk)
    print(index)


if __name__ == "__main__":
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == "unzip-utf8":
        unzip_utf8(*args)
    elif cmd == "find-geojson":
        find_geojson(*args)
    elif cmd == "checkpoint":
        checkpoint(args)
    elif cmd == "validate":
        validate(*args)
    elif cmd == "zip-tiles":
        zip_tiles(*args)
    elif cmd == "split":
        split(*args)
    else:
        sys.exit(f"Lenh khong hop le: {cmd}")
