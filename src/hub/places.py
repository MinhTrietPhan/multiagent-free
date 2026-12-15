"""Places near somewhere, from OpenStreetMap through the free Photon service (no key, no model): "quán cà phê ở quận 1".

Photon gives names and addresses. It does not know prices, ratings, phone numbers or opening hours.
"""
from __future__ import annotations

import json
import re

from .schedules import fold

URL = "https://photon.komoot.io/api/"
VIETNAM = "102,8,110,24"
# folded words → (OpenStreetMap tags, words to search names with)
KINDS = {
    "quan ca phe|quan cafe|ca phe|cafe|coffee": (["amenity:cafe"], ["cà phê", "coffee", "cafe", "quán"]),
    "nha hang|quan an|quan nhau|an uong": (["amenity:restaurant", "amenity:fast_food"], ["nhà hàng", "quán", "bếp", "phở", "lẩu"]),
    "khach san|homestay|nha nghi|resort": (["tourism:hotel", "tourism:guest_house"], ["khách sạn", "hotel", "homestay", "nhà nghỉ"]),
    "nha thuoc|hieu thuoc|quay thuoc": (["amenity:pharmacy"], ["nhà thuốc", "pharmacy", "thuốc"]),
    "benh vien": (["amenity:hospital"], ["bệnh viện", "hospital"]),
    "phong kham": (["amenity:clinic", "amenity:doctors"], ["phòng khám", "clinic"]),
    "truong mam non|mam non|nha tre|mau giao": (["amenity:kindergarten"], ["mầm non", "mẫu giáo", "trường"]),
    "truong hoc|truong tieu hoc|truong thcs|truong thpt": (["amenity:school"], ["trường", "tiểu học", "trung học"]),
    "cay atm|atm": (["amenity:atm"], ["atm", "ngân hàng"]),
    "ngan hang": (["amenity:bank"], ["ngân hàng", "bank"]),
    "cay xang|tram xang": (["amenity:fuel"], ["xăng", "petrolimex", "trạm"]),
    "sieu thi": (["shop:supermarket"], ["siêu thị", "mart", "co.op"]),
    "cua hang tien loi": (["shop:convenience"], ["circle k", "family mart", "winmart", "cửa hàng"]),
    "cong vien": (["leisure:park"], ["công viên", "park"]),
    "bao tang": (["tourism:museum"], ["bảo tàng", "museum"]),
    "khu vui choi|cho choi": (["leisure:playground", "tourism:theme_park"], ["khu vui chơi", "kid", "trẻ em"]),
    "phong gym|gym": (["leisure:fitness_centre"], ["gym", "fitness"]),
}
MISSING = re.compile(r"\b(?:gia|danh gia|sao|gio mo cua|dien thoai|so dt|sdt|website|menu)\b")


def parse(query: str) -> tuple[list[str], list[str], str] | None:
    """(tags, name words, area) for "<kind> … ở/tại/gần <area>"."""
    folded = " ".join(fold(query).split())
    area = re.search(r"\b(?:o|tai|gan|quanh)\s+(?P<area>.+?)(?=\s*(?:,|;|kem|co |gom |voi |bao gom|$))", folded)
    if not area:
        return None
    head = folded[:area.start()]
    for words, (tags, names) in KINDS.items():
        if re.search(rf"\b(?:{words})\b", head):
            return tags, names, area["area"].strip(" .")
    return None


def _get(params: list[tuple[str, str]]) -> list[dict]:
    from .agents.research.collectors.search import _http_get
    return json.loads(_http_get(URL, params, timeout=15)).get("features") or []


def _bare(name: str) -> str:
    return re.sub(r"^(?:tp\.?|thanh pho|quan|huyen|thi xa|phuong|xa|tinh)\s+(?=\D)", "", " ".join(fold(name).split()))


def locate(area: str, get=_get) -> dict | None:
    """{"name", "box": (west, south, east, north)} of a district or a town."""
    area = re.sub(r"\b(?:tphcm|tp hcm|hcm|sai gon|sg)\b", "thanh pho ho chi minh", area)
    if re.fullmatch(r"(?:quan|q\.?) ?\d{1,2}", area):                  # numbered districts exist only there
        area = "quan " + re.sub(r"\D", "", area) + " thanh pho ho chi minh"
    first = area.split(",")[0]
    for tag in ("boundary", "place"):
        for found in get([("q", area), ("limit", "8"), ("bbox", VIETNAM), ("osm_tag", tag)]):
            info = found["properties"]
            name = " ".join(fold(info.get("name") or "").split())
            if not name or not (re.search(rf"(?:^|\b){re.escape(name)}\b", first) or _bare(name) and re.search(rf"\b{re.escape(_bare(name))}\b", first)
                                and not _bare(name).isdigit()):
                continue
            lon, lat = found["geometry"]["coordinates"]
            west, north, east, south = info.get("extent") or (lon - .02, lat + .02, lon + .02, lat - .02)
            if east - west > 0.35 or north - south > 0.35:             # a whole province: the middle of the town is meant
                west, east, south, north = lon - .06, lon + .06, lat - .06, lat + .06
            return {"name": info["name"], "box": (west, south, east, north)}
    return None


def find(query: str, count: int, get=_get) -> tuple[str, list[list[str]]] | None:
    """(area name, rows of [name, address, ward, city, map link]); None when the question is not about places."""
    wanted = parse(query)
    if wanted is None:
        return None
    tags, names, area = wanted
    place = locate(area, get)
    if place is None:
        return None
    rows, seen = [], set()
    for word in names:
        if len(rows) >= count:
            break
        for found in get([("q", word), ("limit", "50"), ("bbox", ",".join(f"{v:.5f}" for v in place["box"])),
                          *(("osm_tag", tag) for tag in tags)]):
            info = found["properties"]
            name = " ".join((info.get("name") or "").split())
            key = (fold(name), info.get("street"))
            if not name or key in seen:
                continue
            seen.add(key)
            lon, lat = found["geometry"]["coordinates"]
            address = " ".join(x for x in (info.get("housenumber"), info.get("street")) if x)
            rows.append([name, address, info.get("district") or info.get("locality") or "", info.get("city") or info.get("state") or "",
                         f"https://www.google.com/maps/search/?api=1&query={lat:.6f},{lon:.6f}"])
    rows.sort(key=lambda r: not r[1])                                   # those with an address first
    return place["name"], rows[:count]
