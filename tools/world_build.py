#!/usr/bin/env python3
# HUD MAPS - Dung du lieu offline NUOC NGOAI theo tung tinh (khong dung cho Viet Nam: du lieu VN giu nguyen quy trinh cu).
# Cac buoc:  boundaries -> (planetiler) -> split-map -> places -> (valhalla) -> split-routing -> meta
# Moi tinh: map.mbtiles (ban do + toa nha), places.sqlite (quan xa, dia diem, dia chi), routing.zip (duong nho trong tinh).
# Moi nuoc: core.zip = duong lon ca nuoc (Valhalla cap 0 va 1) de di tu tinh nay sang tinh kia khong bi gioi han.
import argparse, gzip, hashlib, json, math, os, re, sqlite3, sys, unicodedata, zipfile
from collections import defaultdict
from pathlib import Path

from shapely import wkb as shp_wkb
from shapely.geometry import shape, mapping, box, Point, LineString, Polygon
from shapely.ops import unary_union, transform, linemerge
from shapely.prepared import prep
try:
    from shapely.validation import make_valid
except Exception:  # shapely < 1.8
    make_valid = lambda g: g.buffer(0)

MAX_LAT = 85.0511287798066


# ----------------------------------------------------------------------------- chung
def ascii_fold(s):
    s = unicodedata.normalize('NFKD', str(s or ''))
    s = ''.join(c for c in s if not unicodedata.combining(c))
    return s.replace('đ', 'd').replace('Đ', 'D')


def slugify(s, maxlen=34):
    v = re.sub(r'[^A-Za-z0-9]+', '-', ascii_fold(s)).strip('-').lower()
    return v[:maxlen].strip('-')


def norm(s):
    # Giong het chuan hoa trong HudOfflineMapModule.kt (khong dau, chi a-z0-9).
    s = unicodedata.normalize('NFD', str(s or '').lower())
    s = ''.join(c for c in s if unicodedata.category(c) != 'Mn')
    return re.sub(r'[^a-z0-9]+', ' ', s.replace('đ', 'd')).strip()


def md5_file(p):
    h = hashlib.md5()
    with open(p, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def load_provinces(d):
    d = Path(d)
    info = json.loads((d / 'provinces.json').read_text(encoding='utf-8'))
    out = []
    for p in info['provinces']:
        gj = json.loads((d / p['slug'] / 'province.geojson').read_text(encoding='utf-8'))
        g = shape(gj['features'][0]['geometry'])
        out.append((p, g, prep(g)))
    return info, out


# ----------------------------------------------------------------------------- 1. ranh gioi tinh
def cmd_boundaries(a):
    import osmium
    fab = osmium.geom.WKBFactory()
    iso = a.iso.upper()
    levels = [x.strip() for x in a.levels.split(',') if x.strip()]
    found = defaultdict(list)   # level -> [(tags, geom)]
    countries = []

    class H(osmium.SimpleHandler):
        def area(self, ar):
            t = ar.tags
            if t.get('boundary') != 'administrative':
                return
            lvl = t.get('admin_level', '')
            if lvl != '2' and lvl not in levels:
                return
            try:
                g = shp_wkb.loads(fab.create_multipolygon(ar), hex=True)
            except Exception:
                return
            if g.is_empty:
                return
            if not g.is_valid:
                g = make_valid(g)
            tags = {k: t.get(k) for k in ('name', 'name:en', 'int_name', 'name:vi', 'ISO3166-1', 'ISO3166-1:alpha2', 'ISO3166-2', 'admin_level') if t.get(k)}
            if lvl == '2':
                if (tags.get('ISO3166-1') or tags.get('ISO3166-1:alpha2') or '').upper() == iso:
                    countries.append(g)
            else:
                found[lvl].append((tags, g))

    H().apply_file(a.pbf, locations=True, idx='flex_mem')

    # Tinh co ma ISO nhung osmium khong dung duoc vung (ranh gioi bi cat o mep ban trich, vd. Hai Nam, Phuc Kien, Tay Tang):
    # ghep lai tu cac duong ranh gioi cua quan he, dau nao ho thi noi thang lai.
    have_iso = {(t.get('ISO3166-2') or '').upper() for lv in levels for t, g in found.get(lv, [])}
    rels = {}

    class R(osmium.SimpleHandler):
        def relation(self, r):
            t = r.tags
            if t.get('boundary') != 'administrative' or t.get('admin_level', '') not in levels:
                return
            iso2 = (t.get('ISO3166-2') or '').upper()
            if not iso2.startswith(iso + '-') or iso2 in have_iso:
                return
            ways = [m.ref for m in r.members if m.type == 'w' and m.role in ('outer', '')]
            if ways:
                tags = {k: t.get(k) for k in ('name', 'name:en', 'int_name', 'name:vi', 'ISO3166-2', 'admin_level') if t.get(k)}
                rels[r.id] = (tags, ways)

    R().apply_file(a.pbf)
    if rels:
        need = {w for _, ws in rels.values() for w in ws}
        coords = {}

        class W(osmium.SimpleHandler):
            def way(self, w):
                if w.id in need:
                    try:
                        coords[w.id] = [(n.lon, n.lat) for n in w.nodes]
                    except Exception:
                        pass

        W().apply_file(a.pbf, locations=True, idx='flex_mem')
        for tags, ws in rels.values():
            lines = [LineString(coords[w]) for w in ws if w in coords and len(coords[w]) >= 2]
            if not lines:
                continue
            merged = linemerge(lines)
            parts = list(merged.geoms) if hasattr(merged, 'geoms') else [merged]
            polys = []
            for ln in parts:
                c = list(ln.coords)
                if len(c) < 3:
                    continue
                if c[0] != c[-1]:
                    c = c + [c[0]]
                pg = make_valid(Polygon(c))
                if not pg.is_empty and pg.area > 0:
                    polys.append(pg)
            if not polys:
                continue
            g = unary_union(polys)
            g = unary_union([x for x in getattr(g, 'geoms', [g]) if x.geom_type in ('Polygon', 'MultiPolygon')])
            if g.is_empty:
                continue
            found[tags.get('admin_level')].append((dict(tags, _rebuilt='1'), g))
            print(f"Ghep lai ranh gioi {tags.get('ISO3166-2')} {tags.get('name:en') or tags.get('name')} tu {len(lines)}/{len(ws)} duong")
    if not countries:
        # Ranh gioi quoc gia khong day du trong ban trich (vd. Philippines, ranh gioi tren bien) -> ghep tu cac tinh co ma ISO cua nuoc
        countries = [g for lv in levels for tags, g in found.get(lv, []) if (tags.get('ISO3166-2') or '').upper().startswith(iso + '-')]
        print(f'Khong co ranh gioi quoc gia day du -> ghep tu {len(countries)} vung co ma ISO {iso}')
    if not countries:
        sys.exit(f'Khong tim thay ranh gioi quoc gia {iso} trong {a.pbf}')
    country = unary_union(countries)
    cprep = prep(country.buffer(0.02))
    chosen, chosen_lvl = None, None
    for lvl in levels:
        items = []
        for tags, g in found.get(lvl, []):
            iso2 = (tags.get('ISO3166-2') or '').upper()
            if iso2 and not iso2.startswith(iso + '-'):
                continue
            if not tags.get('_rebuilt') and not cprep.contains(g.representative_point()):
                continue
            items.append((tags, g.intersection(country) if a.clip else g))
        # Bo manh vun (doan ranh gioi lien tinh, vung dat nho le khong co ma ISO): khi phan lon cac tinh co ma ISO thi chi giu tinh co ma.
        n_iso = sum(1 for t, g in items if t.get('ISO3166-2'))
        if items and n_iso >= 0.5 * len([1 for t, g in items if g.area >= 0.05]):
            items = [(t, g) for t, g in items if t.get('ISO3166-2') or g.area >= 0.05]
        items = [(t, g) for t, g in items if g.area >= 0.0005 or len(items) <= 3]
        if 2 <= len(items) <= 150:
            chosen, chosen_lvl = items, lvl
            break
    if chosen is None:
        chosen, chosen_lvl = [({'name': a.country_name, 'name:en': a.country_name}, country)], '2'
        print('Khong co cap tinh phu hop -> ca nuoc la 1 goi')

    # Cắt bỏ vùng biển đảo của Việt Nam (Hoàng Sa, Trường Sa) khỏi tỉnh nước khác: không đưa tên / dữ liệu nước khác vào đó.
    excl = []
    for part in (a.exclude or '').split(';'):
        v = [float(x) for x in part.split(',') if x.strip()]
        if len(v) == 4:
            excl.append(box(*v))
    if excl:
        cut = unary_union(excl)
        chosen = [(t, g.difference(cut)) for t, g in chosen]
        print(f'Da cat {len(excl)} vung bien dao Viet Nam khoi ranh gioi tinh')

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    used = set()
    provinces = []
    for tags, g in sorted(chosen, key=lambda x: (x[0].get('name:en') or x[0].get('name') or '')):
        if g.is_empty:
            continue
        name = tags.get('name') or tags.get('name:en') or 'province'
        name_en = tags.get('name:en') or tags.get('int_name') or name
        base = re.sub(r'\s+(province|region|governorate|municipality|prefecture)$', '', name_en.strip(), flags=re.I)
        base = slugify(base) or slugify(tags.get('ISO3166-2', '')) or 'p'
        slug, i = base, 2
        while slug in used:
            slug = f'{base}-{i}'; i += 1
        used.add(slug)
        pid = f'w-{a.cc.lower()}-{slug}'[:48]
        (out / slug).mkdir(parents=True, exist_ok=True)
        (out / slug / 'province.geojson').write_text(json.dumps({'type': 'FeatureCollection', 'features': [
            {'type': 'Feature', 'properties': {'name': name, 'name_en': name_en}, 'geometry': mapping(g)}]}), encoding='utf-8')
        simp = g.simplify(0.01, preserve_topology=True)
        tol = 0.01
        while len(json.dumps(mapping(simp))) > 24000 and tol < 0.3:
            tol *= 2
            simp = g.simplify(tol, preserve_topology=True)
        minx, miny, maxx, maxy = g.bounds
        provinces.append({'id': pid, 'slug': slug, 'name': name, 'nameEn': name_en,
                          'nameVi': tags.get('name:vi') or '', 'iso': tags.get('ISO3166-2') or '',
                          'bbox': [round(minx, 4), round(miny, 4), round(maxx, 4), round(maxy, 4)],
                          'shape': json.loads(json.dumps(mapping(simp), separators=(',', ':')),
                                              parse_float=lambda v: round(float(v), 4))})
    minx, miny, maxx, maxy = country.bounds
    (out / 'provinces.json').write_text(json.dumps({
        'cc': a.cc.lower(), 'iso': iso, 'name': a.country_name, 'level': chosen_lvl,
        'exclude': [list(b.bounds) for b in excl],
        'bbox': [round(minx, 4), round(miny, 4), round(maxx, 4), round(maxy, 4)],
        'provinces': provinces}, ensure_ascii=False), encoding='utf-8')
    print(f'{iso}: {len(provinces)} goi (admin_level {chosen_lvl})')


# ----------------------------------------------------------------------------- 2. cat ban do theo tinh
def lon_to_x(lon, z):
    return (lon + 180.0) / 360.0 * (1 << z)


def lat_to_y(lat, z):
    lat = max(-MAX_LAT, min(MAX_LAT, lat))
    return (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * (1 << z)


def tile_box(x, y, z):
    n = 1 << z
    w = x / n * 360.0 - 180.0
    e = (x + 1) / n * 360.0 - 180.0
    nn = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
    s = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + 1) / n))))
    return box(w, s, e, nn)


def src_query(src):
    names = {r[0] for r in src.execute("SELECT name FROM sqlite_master")}
    if 'tiles_shallow' in names and 'tiles_data' in names:
        return ("SELECT s.tile_column,s.tile_row,d.tile_data FROM tiles_shallow s JOIN tiles_data d ON d.tile_data_id=s.tile_data_id "
                "WHERE s.zoom_level=? AND s.tile_column BETWEEN ? AND ? AND s.tile_row BETWEEN ? AND ?")
    return ("SELECT tile_column,tile_row,tile_data FROM tiles WHERE zoom_level=? AND tile_column BETWEEN ? AND ? AND tile_row BETWEEN ? AND ?")


def excl_union(info):
    bs = [box(*b) for b in (info.get('exclude') or []) if len(b) == 4]
    return unary_union(bs) if bs else None


def strip_excluded(blob, x, y, z, excl):
    # Bỏ mọi đối tượng (tên, đảo, đường, ranh giới...) nằm trong vùng Hoàng Sa / Trường Sa; chỉ giữ lớp nước biển.
    import mapbox_vector_tile
    raw = bytes(blob)
    gz = raw[:2] == b'\x1f\x8b'
    data = gzip.decompress(raw) if gz else raw
    tile = mapbox_vector_tile.decode(data)
    n = 1 << z
    layers = []
    changed = False
    for name, obj in tile.items():
        ext = int(obj.get('extent') or 4096)

        def to_tile(lon, lat):
            px = (lon_to_x(lon, z) - x) * ext
            py = (1 - (lat_to_y(lat, z) - y)) * ext   # trục y hướng lên như khi giải mã
            return px, py
        minx, miny, maxx, maxy = excl.bounds
        ex = transform(lambda lo, la, zz=None: to_tile(lo, la), excl)
        keep = []
        for f in obj.get('features', []):
            if name != 'water':
                try:
                    if shape(f['geometry']).intersects(ex):
                        changed = True
                        continue
                except Exception:
                    pass
            keep.append({'geometry': f['geometry'], 'properties': f.get('properties') or {}, 'id': f.get('id')})
        layers.append({'name': name, 'features': keep, 'extent': ext})
    if not changed:
        return blob
    out = mapbox_vector_tile.encode(layers, default_options={'extents': layers[0]['extent'] if layers else 4096})
    return gzip.compress(out) if gz else out


def cmd_split_map(a):
    info, provs = load_provinces(a.provinces)
    src = sqlite3.connect(f'file:{Path(a.source).as_posix()}?mode=ro', uri=True)
    meta = dict(src.execute('SELECT name,value FROM metadata'))
    zmin, zmax = int(meta.get('minzoom', 0)), int(meta.get('maxzoom', 14))
    q = src_query(src)
    excl = excl_union(info)
    for p, g, gp in provs:
        dst = Path(a.output) / p['slug'] / 'map.mbtiles'
        tmp = dst.with_suffix('.partial')
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp.unlink(missing_ok=True)
        out = sqlite3.connect(tmp)
        out.execute('CREATE TABLE metadata (name TEXT PRIMARY KEY, value TEXT)')
        out.execute('CREATE TABLE tiles (zoom_level INTEGER NOT NULL, tile_column INTEGER NOT NULL, tile_row INTEGER NOT NULL, tile_data BLOB NOT NULL, PRIMARY KEY (zoom_level,tile_column,tile_row))')
        m = dict(meta)
        minx, miny, maxx, maxy = g.bounds
        m['name'] = f"OpenMapTiles - {p['nameEn']}"
        m['bounds'] = f'{minx:.6f},{miny:.6f},{maxx:.6f},{maxy:.6f}'
        m['center'] = f'{(minx + maxx) / 2:.6f},{(miny + maxy) / 2:.6f},{min(zmax, 10)}'
        out.executemany('INSERT INTO metadata VALUES (?,?)', m.items())
        total = 0
        for z in range(zmin, zmax + 1):
            n = 1 << z
            x0 = max(0, int(lon_to_x(minx, z)) - 1); x1 = min(n - 1, int(lon_to_x(maxx, z)) + 1)
            y0 = max(0, int(lat_to_y(maxy, z)) - 1); y1 = min(n - 1, int(lat_to_y(miny, z)) + 1)
            batch = []
            for x, tms, blob in src.execute(q, (z, x0, x1, n - 1 - y1, n - 1 - y0)):
                tb = tile_box(x, n - 1 - tms, z)
                if z <= 5 or gp.intersects(tb):
                    if excl is not None and excl.intersects(tb.buffer((tb.bounds[2] - tb.bounds[0]) * 1.5)):  # ca phan dem mep o (ten tinh, thanh pho dem toi hon 1 o)
                        blob = strip_excluded(blob, x, n - 1 - tms, z, excl)
                    batch.append((z, x, tms, blob))
                    if len(batch) >= 2000:
                        out.executemany('INSERT OR IGNORE INTO tiles VALUES (?,?,?,?)', batch); total += len(batch); batch = []
            if batch:
                out.executemany('INSERT OR IGNORE INTO tiles VALUES (?,?,?,?)', batch); total += len(batch)
            out.commit()
        ok = out.execute('PRAGMA integrity_check').fetchone()[0]
        out.close()
        if total == 0 or ok != 'ok':
            tmp.unlink(missing_ok=True)
            print(f"  BO QUA {p['slug']}: {total} tile, integrity={ok}")
            continue
        os.replace(tmp, dst)
        print(f"  {p['slug']}: {total:,} tile, {dst.stat().st_size / 1048576:.1f} MiB")


# ----------------------------------------------------------------------------- 3. quan xa, dia diem, dia chi
LAYERS = {'poi': 12, 'transportation_name': 8, 'place': 0, 'housenumber': 14, 'park': 6, 'water_name': 8, 'aerodrome_label': 8}


def place_names(p):
    local = next((p.get(k).strip() for k in ('name', 'name_int') if isinstance(p.get(k), str) and p.get(k).strip()), '')
    latin = next((p.get(k).strip() for k in ('name:latin', 'name_en', 'name:en', 'name_int') if isinstance(p.get(k), str) and p.get(k).strip()), '')
    vi = p.get('name:vi') if isinstance(p.get('name:vi'), str) else ''
    if not local:
        local = latin
    # Ten hien thi: ten tieng Viet neu co, ten chu La-tinh neu ten goc khong phai chu La-tinh (Thai, Lao, Khmer, A-rap, Hy Lap...).
    if vi.strip():
        display = vi.strip()
    elif norm(local):
        display = local
    elif latin:
        display = f'{latin} ({local})' if local and local != latin else latin
    else:
        display = local
    keys = {norm(x) for x in (display, local, latin, vi) if x and norm(x)}
    return display, keys


def category(layer, p):
    cls, sub = str(p.get('class') or ''), str(p.get('subclass') or '')
    return {'poi': (cls or 'poi', sub), 'transportation_name': ('street', sub or cls), 'place': ('place', sub or cls),
            'housenumber': ('housenumber', ''), 'park': ('park', sub or cls), 'water_name': ('water', sub or cls),
            'aerodrome_label': ('airport', sub or cls)}.get(layer, (layer, sub))


def cmd_places(a):
    import mapbox_vector_tile
    info, provs = load_provinces(a.provinces)
    src = sqlite3.connect(f'file:{Path(a.source).as_posix()}?mode=ro', uri=True)
    meta = dict(src.execute('SELECT name,value FROM metadata'))
    zmax = int(meta.get('maxzoom', 14))
    names = {r[0] for r in src.execute("SELECT name FROM sqlite_master")}
    if 'tiles_shallow' in names:
        q = ('SELECT s.zoom_level,s.tile_column,s.tile_row,d.tile_data FROM tiles_shallow s JOIN tiles_data d '
             'ON d.tile_data_id=s.tile_data_id WHERE s.zoom_level BETWEEN ? AND ?')
    else:
        q = 'SELECT zoom_level,tile_column,tile_row,tile_data FROM tiles WHERE zoom_level BETWEEN ? AND ?'
    dbs, seen, pend, cnt = {}, defaultdict(set), defaultdict(list), defaultdict(int)
    for p, g, gp in provs:
        path = Path(a.output) / p['slug'] / 'places.sqlite'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        c = sqlite3.connect(path)
        c.execute('''CREATE TABLE places (id INTEGER PRIMARY KEY, name TEXT NOT NULL, normalized_name TEXT NOT NULL,
            category TEXT NOT NULL, subtype TEXT, lat REAL NOT NULL, lon REAL NOT NULL, source_layer TEXT NOT NULL, province TEXT NOT NULL)''')
        c.execute('CREATE TABLE search_meta (key TEXT PRIMARY KEY, value TEXT)')
        c.executemany('INSERT INTO search_meta VALUES (?,?)', [('schema_version', '1'), ('source', f"OpenMapTiles {info['name']}"),
                                                               ('normalization', 'lowercase + remove diacritics, latin names')])
        dbs[p['slug']] = (c, path)
    ins = 'INSERT INTO places(name,normalized_name,category,subtype,lat,lon,source_layer,province) VALUES (?,?,?,?,?,?,?,?)'
    for z, x, tms, blob in src.execute(q, (6, zmax)):
        try:
            data = bytes(blob)
            if data[:2] == b'\x1f\x8b':
                data = gzip.decompress(data)
            tile = mapbox_vector_tile.decode(data)
        except Exception:
            continue
        n = 1 << z
        ty = n - 1 - tms
        tb = tile_box(x, ty, z)
        cands = [(p, gp) for p, g, gp in provs if gp.intersects(tb)]
        if not cands:
            continue
        for layer, obj in tile.items():
            if layer not in LAYERS or z < LAYERS[layer]:
                continue
            ext = int(obj.get('extent') or 4096)
            for f in obj.get('features', []):
                pr = f.get('properties') or {}
                display, keys = place_names(pr)
                if layer == 'housenumber' and not display and pr.get('housenumber') is not None:
                    display = 'No. ' + str(pr.get('housenumber')).strip(); keys = {norm(display)}
                if not display or not keys:
                    continue
                try:
                    geo = shape(f.get('geometry') or {})
                    if geo.is_empty:
                        continue
                    pt = geo.representative_point()
                    # mapbox_vector_tile tra truc y huong len (y_coord_down=False) -> doi lai
                    gx, gy = x + pt.x / ext, ty + (1 - pt.y / ext)
                    lon = gx / n * 360.0 - 180.0
                    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * gy / n))))
                except Exception:
                    continue
                cat, sub = category(layer, pr)
                P = Point(lon, lat)
                for p, gp in cands:
                    if not gp.covers(P):
                        continue
                    for k in keys:
                        key = (k, cat, round(lat, 3), round(lon, 3))
                        if key in seen[p['slug']]:
                            continue
                        seen[p['slug']].add(key)
                        pend[p['slug']].append((display, k, cat, sub, lat, lon, layer, p['nameEn']))
                        cnt[p['slug']] += 1
                    if len(pend[p['slug']]) >= 5000:
                        dbs[p['slug']][0].executemany(ins, pend[p['slug']]); dbs[p['slug']][0].commit(); pend[p['slug']].clear()
                    break
    for slug, (c, path) in dbs.items():
        if pend[slug]:
            c.executemany(ins, pend[slug])
        c.execute('CREATE INDEX idx_places_name ON places(normalized_name)')
        c.execute('CREATE INDEX idx_places_category ON places(category)')
        c.execute('CREATE INDEX idx_places_latlon ON places(lat,lon)')
        c.execute('INSERT OR REPLACE INTO search_meta VALUES (?,?)', ('record_count', str(cnt[slug])))
        c.commit(); c.execute('VACUUM'); c.close()
        print(f'  {slug}: {cnt[slug]:,} dia diem')


# ----------------------------------------------------------------------------- 4. cat dinh tuyen Valhalla
TILE_SIZE = {0: 4.0, 1: 1.0, 2: 0.25}


def gph_box(rel):
    parts = rel.replace('\\', '/').split('/')
    level = int(parts[0])
    tid = int(''.join(parts[1:])[:-4])
    size = TILE_SIZE[level]
    ncols = int(round(360.0 / size))
    row, col = divmod(tid, ncols)
    w, s = -180.0 + col * size, -90.0 + row * size
    return level, box(w, s, w + size, s + size)


def cmd_split_routing(a):
    info, provs = load_provinces(a.provinces)
    root = Path(a.tiles)
    files = sorted(p for p in root.rglob('*.gph'))
    if len(files) < 1:
        sys.exit('Khong co o do thi .gph')
    core, per = [], defaultdict(list)
    for f in files:
        rel = f.relative_to(root).as_posix()
        level, b = gph_box(rel)
        ex_r = excl_union(info)
        if ex_r is not None and ex_r.contains(b):
            continue  # o do thi nam tron trong vung Hoang Sa / Truong Sa: bo
        if level < 2:
            core.append((f, rel)); continue
        for p, g, gp in provs:
            if gp.intersects(b.buffer(0.02)):
                per[p['slug']].append((f, rel))
    out = Path(a.output)

    def write_zip(path, items):
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for f, rel in items:
                z.write(f, 'valhalla_tiles/' + rel)
    write_zip(out / 'core.zip', core)
    print(f'  core: {len(core)} o (duong lon ca nuoc), {(out / "core.zip").stat().st_size / 1048576:.1f} MiB')
    for p, g, gp in provs:
        items = per.get(p['slug'], [])
        if not items:
            continue
        write_zip(out / p['slug'] / 'routing.zip', items)
        print(f"  {p['slug']}: {len(items)} o, {(out / p['slug'] / 'routing.zip').stat().st_size / 1048576:.1f} MiB")


# ----------------------------------------------------------------------------- 5. meta.json cua nuoc
def cmd_meta(a):
    info, provs = load_provinces(a.provinces)
    out = Path(a.output)
    base = a.base.rstrip('/')
    etags = json.loads(Path(a.etags).read_text()) if a.etags and Path(a.etags).is_file() else {}

    def fileinfo(rel):
        p = out / rel
        if not p.is_file():
            return None
        key = f'world/v1/{info["cc"]}/{rel}'
        return {'url': f'{base}/{info["cc"]}/{rel}', 'size': p.stat().st_size,
                'version': etags.get(key) or md5_file(p)}
    core = fileinfo('core.zip')
    plist = []
    for p, g, gp in provs:
        item = dict(p)
        item.pop('slug', None)
        for k, fn in (('map', 'map.mbtiles'), ('places', 'places.sqlite'), ('routing', 'routing.zip')):
            fi = fileinfo(f"{p['slug']}/{fn}")
            if fi:
                item[k] = fi
        if 'map' in item:
            plist.append(item)
    meta = {'schemaVersion': 1, 'cc': info['cc'], 'iso': info['iso'], 'name': info['name'], 'bbox': info['bbox'],
            'routingDataset': info['cc'], 'core': core, 'builtAt': a.built_at, 'provinces': plist}
    (out / 'meta.json').write_text(json.dumps(meta, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    tot = sum(x.get(k, {}).get('size', 0) for x in plist for k in ('map', 'places', 'routing')) + (core or {}).get('size', 0)
    print(f"{info['iso']}: {len(plist)} tinh, tong {tot / 1048576:.0f} MiB")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    b = sub.add_parser('boundaries'); b.add_argument('--pbf', required=True); b.add_argument('--cc', required=True)
    b.add_argument('--iso', required=True); b.add_argument('--levels', default='4'); b.add_argument('--country-name', required=True)
    b.add_argument('--clip', action='store_true'); b.add_argument('--out', required=True)
    b.add_argument('--exclude', default='')  # "minlon,minlat,maxlon,maxlat;..." vung cat bo (Hoang Sa, Truong Sa)
    s = sub.add_parser('split-map'); s.add_argument('--source', required=True); s.add_argument('--provinces', required=True); s.add_argument('--output', required=True)
    p = sub.add_parser('places'); p.add_argument('--source', required=True); p.add_argument('--provinces', required=True); p.add_argument('--output', required=True)
    r = sub.add_parser('split-routing'); r.add_argument('--tiles', required=True); r.add_argument('--provinces', required=True); r.add_argument('--output', required=True)
    m = sub.add_parser('meta'); m.add_argument('--provinces', required=True); m.add_argument('--output', required=True)
    m.add_argument('--base', required=True); m.add_argument('--etags', default=''); m.add_argument('--built-at', default='')
    a = ap.parse_args()
    {'boundaries': cmd_boundaries, 'split-map': cmd_split_map, 'places': cmd_places,
     'split-routing': cmd_split_routing, 'meta': cmd_meta}[a.cmd](a)


if __name__ == '__main__':
    main()
