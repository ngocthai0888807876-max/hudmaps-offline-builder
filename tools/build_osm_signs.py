#!/usr/bin/env python3
"""HUD MAPS - Tao o du lieu bien bao / den / camera / duong tu file OSM Viet Nam.

Muc dich: khi tat ca may chu Overpass bi sap, Worker hudmaps-core van tra duoc du lieu
giong het truy van Overpass cua app (node bien bao, den, camera, tram thu phi, can,
truong hoc, benh vien + way highway + relation cam re) tu cac o tren R2.

Dau ra: <out>/<lat>_<lon>.xml.gz, moi o 0.02 do (~2,2 km). Moi dong la 1 phan tu XML
hoan chinh (node / way / relation) de Worker chi can noi chuoi va bo dong trung.
Cach chay:  python build_osm_signs.py vietnam-latest.osm.pbf /mnt/work/signs
"""
import gzip, math, os, re, subprocess, sys, json
from xml.sax.saxutils import quoteattr
import osmium

TILE = 0.02
POI_AMENITY = {"school", "kindergarten", "hospital", "clinic", "doctors"}
POI_HEALTH = {"hospital", "clinic", "doctor", "centre"}
POI_HIGHWAY = {"traffic_signals", "speed_camera", "weigh_station", "toll_gantry"}
SIGN_KEYS = ("traffic_sign", "traffic_sign:forward", "traffic_sign:backward", "city_limit")
# Way highway lay de gan canh bao vao dung duong/chieu; bo loai cho nguoi di bo / xe dap.
SKIP_HW = {"footway", "path", "steps", "cycleway", "bridleway", "pedestrian", "corridor", "elevator",
           "proposed", "construction", "abandoned", "platform", "bus_stop", "raceway", "escape", "via_ferrata"}
KEEP_WAY_TAG = re.compile(r"^(highway|name|name:vi|ref|oneway.*|junction|lanes.*|maxspeed.*|minspeed.*|access|motor_vehicle.*|"
                          r"motorcar.*|motorcycle.*|hgv.*|bridge|tunnel|layer|amenity|healthcare|toll|surface|turn:lanes.*|"
                          r"destination.*|int_ref|official_name|alt_name|traffic_sign.*|zone:.*|source:maxspeed)$")


def tkey(lat, lon):
    return f"{math.floor(lat / TILE)}_{math.floor(lon / TILE)}"


def tags_xml(tags):
    return "".join(f"<tag k={quoteattr(k)} v={quoteattr(v)}/>" for k, v in tags)


def is_poi(t):
    if t.get("amenity") in POI_AMENITY or t.get("healthcare") in POI_HEALTH:
        return True
    if t.get("highway") in POI_HIGHWAY or t.get("amenity") == "weighbridge" or t.get("barrier") == "toll_booth":
        return True
    return any(k in t for k in SIGN_KEYS)


class H(osmium.SimpleHandler):
    def __init__(self, out):
        super().__init__()
        self.out = out
        self.way_tiles = {}
        self.n_poi = self.n_way = self.n_rel = 0

    def node(self, n):
        t = n.tags
        if not len(t) or not is_poi(t) or not n.location.valid():
            return
        lat, lon = n.location.lat, n.location.lon
        line = f'<node id="{n.id}" lat="{lat:.7f}" lon="{lon:.7f}">{tags_xml((x.k, x.v) for x in t)}</node>'
        self.out.write(f"{tkey(lat, lon)}\t0\t{line}\n")
        self.n_poi += 1

    def way(self, w):
        t = w.tags
        hw = t.get("highway")
        poi = t.get("amenity") in POI_AMENITY or t.get("healthcare") in POI_HEALTH
        if not ((hw and hw not in SKIP_HW) or poi):
            return
        pts = []
        for nd in w.nodes:
            if nd.location.valid():
                pts.append((nd.ref, nd.location.lat, nd.location.lon))
        if len(pts) < 2 and not poi:
            return
        if not pts:
            return
        keep = [(x.k, x.v) for x in t if poi or KEEP_WAY_TAG.match(x.k)]
        nds = "".join(f'<nd ref="{r}"/>' for r, _, _ in pts)
        line = f'<way id="{w.id}">{nds}{tags_xml(keep)}</way>'
        tiles = set()
        for _, la, lo in pts:
            tiles.add(tkey(la, lo))
        # Doan way dai di qua o ma khong co node nao nam trong o: them o nam giua 2 node lien tiep.
        for (_, a1, o1), (_, a2, o2) in zip(pts, pts[1:]):
            steps = int(max(abs(a2 - a1), abs(o2 - o1)) / (TILE / 2))
            for i in range(1, steps + 1):
                f = i / (steps + 1)
                tiles.add(tkey(a1 + (a2 - a1) * f, o1 + (o2 - o1) * f))
        for tk in tiles:
            self.out.write(f"{tk}\t2\t{line}\n")
            for r, la, lo in pts:
                self.out.write(f'{tk}\t1\t<node id="{r}" lat="{la:.7f}" lon="{lo:.7f}"/>\n')
        if hw:
            self.way_tiles[w.id] = tuple(tiles)
        self.n_way += 1

    def relation(self, r):
        t = r.tags
        if t.get("type") != "restriction":
            return
        tiles = set()
        mem = []
        for m in r.members:
            typ = {"n": "node", "w": "way", "r": "relation"}[m.type]
            mem.append(f'<member type="{typ}" ref="{m.ref}" role={quoteattr(m.role)}/>')
            if m.type == "w" and m.ref in self.way_tiles:
                tiles.update(self.way_tiles[m.ref])
        if not tiles:
            return
        line = f'<relation id="{r.id}">{"".join(mem)}{tags_xml((x.k, x.v) for x in t)}</relation>'
        for tk in tiles:
            self.out.write(f"{tk}\t3\t{line}\n")
        self.n_rel += 1


def main():
    pbf, outdir = sys.argv[1], sys.argv[2]
    os.makedirs(outdir, exist_ok=True)
    work = os.path.dirname(os.path.abspath(outdir)) or "."
    raw = os.path.join(work, "signs_raw.tsv")
    with open(raw, "w", encoding="utf-8", buffering=8 << 20) as f:
        h = H(f)
        h.apply_file(pbf, locations=True, idx="flex_mem")
    print(f"POI node: {h.n_poi} | way: {h.n_way} | restriction: {h.n_rel}", flush=True)
    srt = raw + ".sorted"
    env = dict(os.environ, LC_ALL="C")
    subprocess.run(["sort", "-u", "-S", "3G", "-T", work, "--parallel=4", "-o", srt, raw], check=True, env=env)
    os.remove(raw)
    tiles = 0
    total = 0
    cur = None
    buf = []

    def flush():
        nonlocal tiles, total
        if cur is None or not buf:
            return
        data = ("\n".join(buf) + "\n").encode("utf-8")
        p = os.path.join(outdir, cur + ".xml.gz")
        with open(p, "wb") as g:
            g.write(gzip.compress(data, 6))
        tiles += 1
        total += os.path.getsize(p)

    seen = set()
    with open(srt, encoding="utf-8") as f:
        for ln in f:
            tk, kind, el = ln.rstrip("\n").split("\t", 2)
            if tk != cur:
                flush()
                cur, buf, seen = tk, [], set()
            # bo node skel trung voi node POI (POI co the cung la node cua way)
            idm = el[: el.find('"', el.find('id="') + 4) + 1]
            if idm in seen:
                continue
            seen.add(idm)
            buf.append(el)
    flush()
    os.remove(srt)
    meta = {"tileDeg": TILE, "tiles": tiles, "bytes": total, "poi": h.n_poi, "ways": h.n_way, "restrictions": h.n_rel}
    with open(os.path.join(outdir, "meta.json"), "w") as f:
        json.dump(meta, f)
    print(json.dumps(meta), flush=True)
    if tiles < 5000 or h.n_poi < 5000:
        sys.exit("So o / so diem qua it - dung")


if __name__ == "__main__":
    main()
