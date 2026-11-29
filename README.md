# HUD MAPS - Offline map builder

Tự động dựng và cập nhật dữ liệu ngoại tuyến cho app HUD MAPS mỗi tuần (GitHub Actions, miễn phí):

- **Bản đồ 34 tỉnh** (OpenMapTiles z0–16, Planetiler) → `provinces/<tỉnh>/map.mbtiles`
- **Dữ liệu tìm kiếm** → `provinces/<tỉnh>/places.sqlite`
- **Định tuyến Valhalla** → `routing/vietnam/PART_xxx.bin` (ZIP cắt 90 MiB)

Nguồn: OpenStreetMap (Geofabrik), ranh giới tỉnh từ
[vietnamese-provinces-database](https://github.com/thanglequoc/vietnamese-provinces-database).

## Cài đặt (1 lần)

Settings → Secrets and variables → Actions → New repository secret:

| Tên | Giá trị |
|---|---|
| `R2_ACCESS_KEY_ID` | Access Key ID của khoá R2 (chỉ quyền Object Read & Write bucket `hudmaps-offline`) |
| `R2_SECRET_ACCESS_KEY` | Secret Access Key |
| `R2_ACCOUNT_ID` | Phần `xxxx` trong `https://xxxx.r2.cloudflarestorage.com` |

## Chạy

- Tự chạy: Chủ nhật 02:00 (giờ Việt Nam). Không có OSM mới thì bỏ qua.
- Chạy tay: tab **Actions** → *Cap nhat ban do offline* → **Run workflow**.
- Trạng thái lần chạy gần nhất: `state/last.json`.

Bất kỳ bước kiểm tra nào thất bại thì không upload — dữ liệu trên R2 giữ nguyên bản cũ.

Map data © OpenStreetMap contributors (ODbL), © OpenMapTiles.
