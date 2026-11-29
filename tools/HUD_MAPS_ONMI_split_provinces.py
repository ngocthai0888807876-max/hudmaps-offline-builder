#!/usr/bin/env python3
# HUD MAPS ONMI - Split nationwide vector MBTiles into province packages.
# Source MBTiles is read-only. Output is resumable by province and zoom.
import argparse
import json
import math
import os
import re
import shutil
import sqlite3
import sys
import time
import unicodedata
from pathlib import Path

try:
    from shapely.geometry import shape, box
except ImportError:
    print("THIEU SHAPELY. Cai dat bang: python -m pip install shapely")
    raise

DEFAULT_SOURCE = Path(r"D:\HUD_MAPS_ONMI\output\vietnam-vector-z16.mbtiles")
DEFAULT_GEOJSON = Path(
    r"C:\vietnamese-provinces-database-master\vietnamese-provinces-database-master"
    r"\dataset-generation-scripts\resources\gis\geojson_11Mar2026"
)
DEFAULT_OUTPUT = Path(r"D:\HUD_MAPS_ONMI\provinces")
MAX_LAT = 85.0511287798066

def slugify(value):
    value = unicodedata.normalize("NFKD", value)
    value = "".join(c for c in value if not unicodedata.combining(c))
    value = value.replace("đ", "d").replace("Đ", "D")
    value = re.sub(r"[^A-Za-z0-9]+", "-", value).strip("-").lower()
    return value

def lon_to_x(lon, z):
    n = 1 << z
    return (lon + 180.0) / 360.0 * n

def lat_to_y(lat, z):
    lat = max(-MAX_LAT, min(MAX_LAT, lat))
    lat_rad = math.radians(lat)
    n = 1 << z
    return (1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n

def tile_bounds_xyz(x, y, z):
    n = 1 << z
    west = x / n * 360.0 - 180.0
    east = (x + 1) / n * 360.0 - 180.0
    north = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    south = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + 1) / n))))
    return west, south, east, north

def create_output_db(path, metadata):
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA temp_store=FILE")
    con.execute("CREATE TABLE IF NOT EXISTS metadata (name TEXT PRIMARY KEY, value TEXT)")
    con.execute("""CREATE TABLE IF NOT EXISTS tiles (
        zoom_level INTEGER NOT NULL,
        tile_column INTEGER NOT NULL,
        tile_row INTEGER NOT NULL,
        tile_data BLOB NOT NULL,
        PRIMARY KEY (zoom_level, tile_column, tile_row)
    )""")
    con.execute("""CREATE TABLE IF NOT EXISTS split_progress (
        zoom_level INTEGER PRIMARY KEY,
        tile_count INTEGER NOT NULL,
        finished_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    existing = dict(con.execute("SELECT name,value FROM metadata"))
    if not existing:
        con.executemany("INSERT INTO metadata(name,value) VALUES (?,?)", metadata.items())
    con.commit()
    return con

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    ap.add_argument("--geojson", type=Path, default=DEFAULT_GEOJSON)
    ap.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    ap.add_argument("--minzoom", type=int, default=0)
    ap.add_argument("--maxzoom", type=int, default=16)
    ap.add_argument("--batch", type=int, default=2000)
    args = ap.parse_args()

    if not args.source.is_file():
        sys.exit(f"KHONG TIM THAY MBTiles: {args.source}")
    if not args.geojson.is_dir():
        sys.exit(f"KHONG TIM THAY THU MUC GEOJSON: {args.geojson}")
    files = sorted(args.geojson.glob("*/province.geojson"))
    if len(files) != 34:
        sys.exit(f"Can dung 34 file */province.geojson, hien co: {len(files)}")

    args.output.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f"file:{args.source.as_posix()}?mode=ro", uri=True)
    src.execute("PRAGMA query_only=ON")
    src.execute("PRAGMA cache_size=-65536")
    metadata = dict(src.execute("SELECT name,value FROM metadata"))
    zmin = max(args.minzoom, int(metadata.get("minzoom", args.minzoom)))
    zmax = min(args.maxzoom, int(metadata.get("maxzoom", args.maxzoom)))
    if zmin > zmax:
        sys.exit("Khoang zoom khong hop le.")

    # Validate source table/view and required columns before doing any work.
    view_sql = src.execute(
        "SELECT sql FROM sqlite_master WHERE type='view' AND name='tiles'"
    ).fetchone()
    if not view_sql:
        sys.exit("Khong tim thay VIEW tiles trong MBTiles nguon.")
    for table, required in (
        ("tiles_shallow", {"zoom_level", "tile_column", "tile_row", "tile_data_id"}),
        ("tiles_data", {"tile_data_id", "tile_data"}),
    ):
        cols = {r[1] for r in src.execute(f"PRAGMA table_info({table})")}
        if not required.issubset(cols):
            sys.exit(f"Cau truc {table} khong dung: {cols}")

    print(f"NGUON: {args.source}")
    print(f"ZOOM: {zmin}-{zmax}; SO TINH: {len(files)}")
    print("Luu y: file nguon chi doc, khong bi sua.")
    print("Moi tile giao voi ranh gioi tinh se duoc dua vao goi tinh do.")
    print("Bat dau...")

    for index, gj_path in enumerate(files, 1):
        folder_name = gj_path.parent.name
        slug = slugify(folder_name)
        final_path = args.output / slug / "map.mbtiles"
        partial_path = args.output / slug / "map.partial.mbtiles"
        final_path.parent.mkdir(parents=True, exist_ok=True)

        if final_path.exists():
            try:
                check = sqlite3.connect(final_path)
                count = check.execute("SELECT COUNT(*) FROM tiles").fetchone()[0]
                integrity = check.execute("PRAGMA integrity_check").fetchone()[0]
                check.close()
                if count > 0 and integrity == "ok":
                    print(f"[{index}/34] BO QUA {folder_name}: da co {count:,} tile, integrity ok")
                    continue
            except Exception:
                pass
            print(f"[{index}/34] Goi cu khong hop le, se tao lai: {folder_name}")
            final_path.unlink(missing_ok=True)

        raw = json.loads(gj_path.read_text(encoding="utf-8"))
        if raw.get("type") != "FeatureCollection" or not raw.get("features"):
            print(f"[{index}/34] BO QUA GeoJSON khong dung: {gj_path}")
            continue
        geom = shape(raw["features"][0]["geometry"])
        if geom.is_empty or not geom.is_valid:
            print(f"[{index}/34] BO QUA hinh hoc loi: {folder_name}")
            continue
        minlon, minlat, maxlon, maxlat = geom.bounds

        province_meta = dict(metadata)
        province_meta["name"] = f"OpenMapTiles - {folder_name}"
        province_meta["description"] = (
            f"Vector tiles clipped by tile intersection with province boundary: {folder_name}"
        )
        province_meta["bounds"] = f"{minlon:.6f},{minlat:.6f},{maxlon:.6f},{maxlat:.6f}"
        province_meta["center"] = (
            f"{(minlon+maxlon)/2:.6f},{(minlat+maxlat)/2:.6f},{min(zmax,10)}"
        )

        out = create_output_db(partial_path, province_meta)
        already = {r[0] for r in out.execute("SELECT zoom_level FROM split_progress")}
        total_tiles = out.execute("SELECT COUNT(*) FROM tiles").fetchone()[0]
        province_count = 0
        print(f"\n[{index}/34] {folder_name} ({slug})")
        print(f"  Pham vi: {minlon:.4f},{minlat:.4f} -> {maxlon:.4f},{maxlat:.4f}")
        if already:
            print(f"  Tiep tuc tu checkpoint; zoom da xong: {sorted(already)}")

        for z in range(zmin, zmax + 1):
            if z in already:
                continue
            n = 1 << z
            # Expand candidate ranges by one tile to avoid floating-point edge misses.
            x0 = max(0, int(math.floor(lon_to_x(minlon, z))) - 1)
            x1 = min(n - 1, int(math.floor(lon_to_x(maxlon, z))) + 1)
            y0 = max(0, int(math.floor(lat_to_y(maxlat, z))) - 1)
            y1 = min(n - 1, int(math.floor(lat_to_y(minlat, z))) + 1)
            # MBTiles stores TMS rows: tms_y = (2**z - 1) - xyz_y.
            tms_low = n - 1 - y1
            tms_high = n - 1 - y0
            query = """
                SELECT s.zoom_level,s.tile_column,s.tile_row,d.tile_data
                FROM tiles_shallow AS s
                JOIN tiles_data AS d ON d.tile_data_id=s.tile_data_id
                WHERE s.zoom_level=? AND s.tile_column BETWEEN ? AND ?
                  AND s.tile_row BETWEEN ? AND ?
                ORDER BY s.tile_column,s.tile_row
            """
            cur = src.execute(query, (z, x0, x1, tms_low, tms_high))
            batch = []
            z_count = 0
            scanned = 0
            for zz, x, tms_y, blob in cur:
                scanned += 1
                xyz_y = n - 1 - tms_y
                west, south, east, north = tile_bounds_xyz(x, xyz_y, z)
                if geom.intersects(box(west, south, east, north)):
                    batch.append((zz, x, tms_y, blob))
                    if len(batch) >= args.batch:
                        out.executemany(
                            "INSERT OR IGNORE INTO tiles VALUES (?,?,?,?)", batch
                        )
                        z_count += len(batch)
                        batch.clear()
            if batch:
                out.executemany("INSERT OR IGNORE INTO tiles VALUES (?,?,?,?)", batch)
                z_count += len(batch)
            out.execute(
                "INSERT OR REPLACE INTO split_progress(zoom_level,tile_count) VALUES (?,?)",
                (z, z_count),
            )
            out.commit()
            province_count += z_count
            print(f"  z{z:02d}: ung vien {scanned:,}, them {z_count:,} tile")

        total_tiles = out.execute("SELECT COUNT(*) FROM tiles").fetchone()[0]
        out.execute("DROP TABLE IF EXISTS split_progress")
        out.execute("CREATE UNIQUE INDEX IF NOT EXISTS tile_index ON tiles(zoom_level,tile_column,tile_row)")
        out.commit()
        integrity = out.execute("PRAGMA integrity_check").fetchone()[0]
        out.close()

        if total_tiles == 0:
            partial_path.unlink(missing_ok=True)
            Path(str(partial_path) + "-wal").unlink(missing_ok=True)
            Path(str(partial_path) + "-shm").unlink(missing_ok=True)
            print("  CANH BAO: khong co tile giao voi tinh; khong tao goi rong.")
            continue

        # Rename only after database is closed and integrity check passes.
        if integrity != "ok":
            print(f"  LOI INTEGRITY: {integrity}; giu file partial de kiem tra.")
            continue
        os.replace(partial_path, final_path)
        Path(str(partial_path) + "-wal").unlink(missing_ok=True)
        Path(str(partial_path) + "-shm").unlink(missing_ok=True)
        size = final_path.stat().st_size
        print(f"  HOAN TAT: {total_tiles:,} tile | {size/1024/1024:.1f} MiB | integrity={integrity}")

    src.close()
    report = args.output / "province_report.txt"
    with report.open("w", encoding="utf-8") as f:
        f.write("HUD MAPS ONMI - BAO CAO GOI MBTILES THEO TINH\n")
        f.write(f"Nguon: {args.source}\n")
        for mb in sorted(args.output.glob("*/map.mbtiles")):
            c = sqlite3.connect(mb)
            count = c.execute("SELECT COUNT(*) FROM tiles").fetchone()[0]
            integrity = c.execute("PRAGMA integrity_check").fetchone()[0]
            zrange = c.execute("SELECT MIN(zoom_level),MAX(zoom_level) FROM tiles").fetchone()
            c.close()
            f.write(f"{mb.parent.name}\t{count}\t{mb.stat().st_size}\tzoom={zrange}\tintegrity={integrity}\n")
    print(f"\nDA XONG. Bao cao: {report}")
    print("Cac goi dang tao do dang co the chay lai cung lenh de tiep tuc.")

if __name__ == "__main__":
    main()
