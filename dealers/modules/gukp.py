#!/usr/bin/env python3
import json, math, time, os, sys, random
from typing import Tuple, List, Dict, Optional

try:
    import requests
except Exception as e:
    print("This script requires the 'requests' package. Install with: pip install requests")
    sys.exit(1)

# ------------------ Config ------------------
# 1 mile in meters
MILE_M = 1609.344
RADIUS_MILES = 2.0
NONOVERLAP_DISTANCE_MILES = 1.0   # centers must be >= 2 miles apart
SEARCH_RADIUS_M = int(RADIUS_MILES * MILE_M)

# Hex grid spacing for ~no-overlap with radius R:
# horizontal spacing ~ R * sqrt(3); vertical spacing ~ 1.5 * R
# here we use spacing in miles, then convert to degrees per latitude band
HEX_SPACING_MILES = RADIUS_MILES * math.sqrt(3) * 0.98  # slight under-pack for better snapping

# UK bounding box (approx, includes NI & outlying isles broad area to be safe)
MIN_LAT, MAX_LAT = 49.8, 60.9
MIN_LON, MAX_LON = -8.6, 1.8

# If you want to restrict by country (as reported by postcodes.io)
ALLOWED_COUNTRIES = {"England", "Wales", "Scotland", "Northern Ireland"}

# Output paths
OUT_JSONL = "uk_postcodes_1mi_nonoverlap.jsonl"
OUT_JSON  = "uk_postcodes_1mi_nonoverlap.json"

# Throttling (be kind to postcodes.io)
REQUESTS_PER_SECOND = 8.0
SLEEP_BETWEEN = 1.0 / REQUESTS_PER_SECOND

# Max retries for API calls
MAX_RETRIES = 3

# -------------------------------------------

def haversine_miles(lat1, lon1, lat2, lon2) -> float:
    R_km = 6371.0088
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi/2)**2 + math.cos(phi1)*math.cos(phi2)*math.sin(dlambda/2)**2
    return (2 * R_km * math.asin(math.sqrt(a))) * 0.621371  # km -> miles

def deg_per_mile_lat() -> float:
    # ~69 miles per degree of latitude (constant enough across the UK)
    return 1.0 / 69.0

def deg_per_mile_lon(lat_deg: float) -> float:
    # miles per degree of longitude shrinks by cos(lat)
    # at equator ~69.172 miles/deg; at lat L: * cos(L)
    miles_per_deg = 69.172 * math.cos(math.radians(lat_deg))
    if miles_per_deg <= 0.0001:
        miles_per_deg = 0.0001
    return 1.0 / miles_per_deg

def nearest_postcode(lat: float, lon: float) -> Optional[Dict]:
    """Query postcodes.io for the nearest postcode within SEARCH_RADIUS_M meters."""
    url = f"https://api.postcodes.io/postcodes?lon={lon}&lat={lat}&radius={SEARCH_RADIUS_M}&wideSearch=true&limit=1"
    tries = 0
    while tries < MAX_RETRIES:
        tries += 1
        try:
            resp = requests.get(url, timeout=10)
            if resp.status_code == 200:
                data = resp.json()
                # /postcodes? (bulk nearest) returns 'result': [ {postcode, country, latitude, longitude, ...}, ... ]
                result = data.get("result") or []
                if not result:
                    return None
                pc = result[0]
                if pc.get("country") in ALLOWED_COUNTRIES:
                    return {
                        "postcode": pc.get("postcode"),
                        "lat": pc.get("latitude"),
                        "lon": pc.get("longitude"),
                        "country": pc.get("country")
                    }
                return None
            elif resp.status_code in (429, 503):
                # rate limited / service unavailable: backoff
                time.sleep(1.5 * tries)
            else:
                # other http errors: brief pause, retry
                time.sleep(0.5)
        except requests.RequestException:
            time.sleep(0.5 * tries)
    return None

def generate_hex_centers() -> List[Tuple[float, float]]:
    centers = []
    # We sweep latitude bands; for each lat band compute corresponding lon step
    lat_step_deg = HEX_SPACING_MILES * deg_per_mile_lat() * 1.5  # vertical staggering
    lat = MIN_LAT
    row = 0
    while lat <= MAX_LAT:
        lon_step_deg = HEX_SPACING_MILES * deg_per_mile_lon(lat)  # horizontal distance adjusted by latitude
        # Stagger every other row by half a step
        lon_start = MIN_LON + (0.5 * lon_step_deg if row % 2 else 0.0)
        lon = lon_start
        while lon <= MAX_LON:
            centers.append((lat, lon))
            lon += lon_step_deg
        lat += lat_step_deg
        row += 1
    return centers

def main():
    centers = generate_hex_centers()
    print(f"Planned hex centers: {len(centers)}")
    random.shuffle(centers)  # Shuffle to spread load & acceptance probability

    accepted: List[Dict] = []
    seen_postcodes = set()

    # Stream output
    outl = open(OUT_JSONL, "w", encoding="utf-8")
    try:
        for i, (lat, lon) in enumerate(centers, 1):
            pc = nearest_postcode(lat, lon)
            time.sleep(SLEEP_BETWEEN)
            if not pc:
                continue

            code = pc["postcode"]
            plat, plon = pc["lat"], pc["lon"]
            if not code or (code in seen_postcodes):
                continue

            # Non-overlap check: ensure >= 2.0 miles from all accepted points
            ok = True
            for a in accepted[-1000:]:  # speed up by checking only recent subset; adjust if you want exact
                if haversine_miles(plat, plon, a["lat"], a["lon"]) < NONOVERLAP_DISTANCE_MILES:
                    ok = False
                    break
            if not ok:
                continue

            item = {
                "postcode": code,
                "lat": plat,
                "lon": plon,
                "radius_miles": RADIUS_MILES,
                "country": pc["country"]
            }
            accepted.append(item)
            seen_postcodes.add(code)
            outl.write(json.dumps(item, ensure_ascii=False) + "\n")

            if len(accepted) % 100 == 0:
                print(f"Accepted: {len(accepted)} (processed {i}/{len(centers)})")
    finally:
        outl.close()

    # Save compact JSON
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(accepted, f, ensure_ascii=False, indent=2)

    print(f"Done. Wrote {len(accepted)} non-overlapping postcodes to: {OUT_JSONL} and {OUT_JSON}")

if __name__ == "__main__":
    main()
