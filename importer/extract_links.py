import json
from pathlib import Path
from typing import List

BASE = "https://www.autotrader.co.uk"


def extract_fpa_links(path: str = "autotrader_response.json") -> List[str]:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"{path} not found")

    with p.open("r", encoding="utf-8") as f:
        data = json.load(f)

    links = []
    # data is an array of objects; find items that contain data.searchResults.listings
    for item in data:
        try:
            listings = item["data"]["searchResults"]["listings"]
        except Exception:
            continue
        for l in listings:
            fl = l.get("fpaLink")
            if fl:
                # normalize
                if fl.startswith("/"):
                    fl = BASE + fl
                links.append(fl)

    return links


if __name__ == "__main__":
    try:
        links = extract_fpa_links()
    except FileNotFoundError as exc:
        print(exc)
        raise SystemExit(1)

    for link in links:
        print(link)

    print(f"Found {len(links)} links")
