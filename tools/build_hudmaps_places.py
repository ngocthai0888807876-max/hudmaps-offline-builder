#!/usr/bin/env python3
# HUD MAPS - Build per-province offline place/address search databases from OpenMapTiles MBTiles.
# Source MBTiles and province GeoJSON files are READ-ONLY. Existing map.mbtiles/Valhalla files are untouched.
# Requirements: pip install mapbox-vector-tile shapely
import argparse, gzip, json, math, re, sqlite3, sys, unicodedata
from pathlib import Path
from collections import defaultdict

try:
    import mapbox_vector_tile
    from shapely.geometry import shape, Point
    from shapely.prepared import prep
    from shapely.ops import transform
except ImportError as e:
    print('THIEU THU VIEN:', e)
    print('Cai dat: python -m pip install mapbox-vector-tile shapely')
    raise

DEFAULT_SOURCE = Path(r'D:\HUD_MAPS_ONMI\output\vietnam-vector-z16.mbtiles')
DEFAULT_GEOJSON = Path(r'C:\vietnamese-provinces-database-master\vietnamese-provinces-database-master\dataset-generation-scripts\resources\gis\geojson_11Mar2026')
DEFAULT_OUTPUT = Path(r'D:\HUD_MAPS_ONMI\provinces')
LAYERS = {'poi','transportation_name','place','housenumber','park','water_name','aerodrome_label'}
MIN_ZOOM = {'poi':12,'transportation_name':8,'place':0,'housenumber':14,'park':6,'water_name':8,'aerodrome_label':8}


def norm(s):
    s = unicodedata.normalize('NFD', str(s or '').lower())
    s = ''.join(c for c in s if unicodedata.category(c) != 'Mn')
    return re.sub(r'[^a-z0-9]+', ' ', s.replace('đ','d')).strip()


def names_from_props(p):
    # Prefer Vietnamese/local name; fall back to the default name.
    for k in ('name:vi','name','name_vi','name_int','name_en'):
        v = p.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ''


def category(layer, p):
    cls = str(p.get('class') or '')
    sub = str(p.get('subclass') or '')
    if layer == 'poi': return cls or 'poi', sub
    if layer == 'transportation_name': return 'street', sub or cls
    if layer == 'place': return 'place', sub or cls
    if layer == 'housenumber': return 'housenumber', ''
    if layer == 'park': return 'park', sub or cls
    if layer == 'water_name': return 'water', sub or cls
    if layer == 'aerodrome_label': return 'airport', sub or cls
    return layer, sub


def to_lonlat_geom(g, x, tms_y, z, extent):
    n = 1 << z
    xyz_y = n - 1 - tms_y
    def cvt(px, py, pz=None):
        gx = x + (px / extent)
        gy = xyz_y + (py / extent)
        lon = gx / n * 360.0 - 180.0
        lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * gy / n))))
        return (lon, lat) if pz is None else (lon, lat, pz)
    return transform(cvt, g)


def create_db(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists(): path.unlink()
    c = sqlite3.connect(path)
    c.execute('PRAGMA journal_mode=WAL')
    c.execute('PRAGMA synchronous=NORMAL')
    c.execute('''CREATE TABLE places (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        normalized_name TEXT NOT NULL,
        category TEXT NOT NULL,
        subtype TEXT,
        lat REAL NOT NULL,
        lon REAL NOT NULL,
        source_layer TEXT NOT NULL,
        province TEXT NOT NULL
    )''')
    c.execute('CREATE INDEX idx_places_name ON places(normalized_name)')
    c.execute('CREATE INDEX idx_places_category ON places(category)')
    c.execute('CREATE INDEX idx_places_latlon ON places(lat,lon)')
    c.execute('CREATE TABLE search_meta (key TEXT PRIMARY KEY, value TEXT)')
    c.executemany('INSERT INTO search_meta VALUES (?,?)', [
        ('schema_version','1'),('source','OpenMapTiles Vietnam vector MBTiles'),
        ('normalization','lowercase + remove Vietnamese diacritics')])
    c.commit()
    return c


def main():
    ap = argparse.ArgumentParser(description='Tao places.sqlite cho 34 tinh tu MBTiles vector')
    ap.add_argument('--source', type=Path, default=DEFAULT_SOURCE)
    ap.add_argument('--geojson', type=Path, default=DEFAULT_GEOJSON)
    ap.add_argument('--output', type=Path, default=DEFAULT_OUTPUT)
    ap.add_argument('--minzoom', type=int, default=6)
    ap.add_argument('--maxzoom', type=int, default=16)
    ap.add_argument('--batch-commit', type=int, default=5000)
    args = ap.parse_args()
    if not args.source.is_file(): sys.exit(f'Khong tim thay MBTiles: {args.source}')
    gj_files = sorted(args.geojson.glob('*/province.geojson'))
    if len(gj_files) != 34: sys.exit(f'Can 34 file */province.geojson, hien co {len(gj_files)}')

    provinces=[]
    for fp in gj_files:
        raw=json.loads(fp.read_text(encoding='utf-8-sig'))
        geom=shape(raw['features'][0]['geometry'])
        if geom.is_empty or not geom.is_valid: raise RuntimeError(f'GeoJSON loi: {fp}')
        provinces.append((fp.parent.name, geom, prep(geom)))

    src=sqlite3.connect(f'file:{args.source.as_posix()}?mode=ro', uri=True)
    src.execute('PRAGMA query_only=ON')
    # This OpenMapTiles file stores tile coordinates in tiles_shallow and
    # compressed vector payloads in tiles_data. Do not assume a `tiles` VIEW exists.
    shallow_cols={r[1] for r in src.execute('PRAGMA table_info(tiles_shallow)')}
    data_cols={r[1] for r in src.execute('PRAGMA table_info(tiles_data)')}
    if not {'zoom_level','tile_column','tile_row','tile_data_id'}.issubset(shallow_cols):
        sys.exit(f'tiles_shallow thieu cot can thiet: {shallow_cols}')
    if not {'tile_data_id','tile_data'}.issubset(data_cols):
        sys.exit(f'tiles_data thieu cot can thiet: {data_cols}')

    outputs={}
    output_paths={}
    seen=defaultdict(set)
    counts=defaultdict(int)
    pending=defaultdict(list)
    for name,_,_ in provinces:
        slug=re.sub(r'[^a-z0-9]+','-',norm(name)).strip('-')
        # Match existing province folder when its normalized name matches.
        folder=None
        if args.output.exists():
            for candidate in args.output.iterdir():
                if candidate.is_dir():
                    candidate_name=re.sub(r'^\d+-','',candidate.name)
                    if norm(candidate_name)==norm(name):
                        folder=candidate; break
        if folder is None: folder=args.output/slug
        db=folder/'places.sqlite'
        output_paths[name]=db
        outputs[name]=create_db(db)
        print('TAO:', db)

    query='''SELECT s.zoom_level,s.tile_column,s.tile_row,d.tile_data
        FROM tiles_shallow AS s
        JOIN tiles_data AS d ON d.tile_data_id=s.tile_data_id
        WHERE s.zoom_level BETWEEN ? AND ?
        ORDER BY s.zoom_level'''
    cur=src.execute(query,(args.minzoom,args.maxzoom))
    scanned=0; decoded=0; inserted=0; decode_errors=0; layer_hits=defaultdict(int)
    for z,x,tms_y,blob in cur:
        scanned+=1
        try:
            data=bytes(blob)
            if data[:2] == b'\x1f\x8b': data=gzip.decompress(data)
            tile=mapbox_vector_tile.decode(data)
        except Exception:
            decode_errors+=1
            continue
        decoded+=1
        candidates=[p for p in provinces]
        for layer, obj in tile.items():
            if layer not in LAYERS or z < MIN_ZOOM[layer]: continue
            layer_hits[layer]+=len(obj.get('features',[]))
            extent=int(obj.get('extent') or 4096)
            for feat in obj.get('features',[]):
                props=feat.get('properties') or {}
                name=names_from_props(props)
                if layer=='housenumber' and not name:
                    hn=props.get('housenumber')
                    if hn is not None: name='So ' + str(hn).strip()
                if not name: continue
                try:
                    geom=shape(feat.get('geometry') or {})
                    if geom.is_empty: continue
                    geo=to_lonlat_geom(geom,x,tms_y,z,extent)
                    if geo.is_empty: continue
                    # representative point is guaranteed to lie on/in the feature geometry.
                    pt=geo.representative_point()
                    lon,lat=float(pt.x),float(pt.y)
                    if not (-180<=lon<=180 and -85.1<=lat<=85.1): continue
                except Exception:
                    continue
                cat,sub=category(layer,props)
                normalized=norm(name)
                if not normalized: continue
                for pname,pgeom,pprep in candidates:
                    if not pprep.covers(Point(lon,lat)): continue
                    # Collapse repeated copies across zoom levels and adjacent tile fragments.
                    key=(normalized,cat,round(lat,3),round(lon,3))
                    if key in seen[pname]: continue
                    seen[pname].add(key)
                    pending[pname].append((name,normalized,cat,sub,lat,lon,layer,pname))
                    counts[pname]+=1; inserted+=1
                    if len(pending[pname])>=args.batch_commit:
                        outputs[pname].executemany('INSERT INTO places(name,normalized_name,category,subtype,lat,lon,source_layer,province) VALUES (?,?,?,?,?,?,?,?)',pending[pname])
                        outputs[pname].commit(); pending[pname].clear()
        if scanned % 10000 == 0:
            print(f'Tiles {scanned:,}; decoded {decoded:,}; records {inserted:,}')

    for pname,con in outputs.items():
        if pending[pname]:
            con.executemany('INSERT INTO places(name,normalized_name,category,subtype,lat,lon,source_layer,province) VALUES (?,?,?,?,?,?,?,?)',pending[pname])
        con.execute('INSERT OR REPLACE INTO search_meta VALUES (?,?)',('record_count',str(counts[pname])))
        con.commit()
        try: con.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        except Exception: pass
        con.close()
        db=output_paths[pname]
        print(f'{pname}: {counts[pname]:,} dia diem | {db}')
    src.close()
    print('LAYER FEATURES:', json.dumps(dict(layer_hits), ensure_ascii=False))
    print(f'HOAN TAT. Tiles da quet: {scanned:,}; giai ma: {decoded:,}; loi giai ma: {decode_errors:,}; ban ghi: {inserted:,}')

if __name__=='__main__': main()
