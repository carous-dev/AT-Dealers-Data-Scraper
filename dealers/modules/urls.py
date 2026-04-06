from pathlib import Path
from typing import Optional, List
import json
import logging

logger = logging.getLogger(__name__)


def _read_env_dealers_url(env_path: Optional[Path] = None) -> Optional[str]:
    """Read DEALERS_URL from a .env file next to repository root or provided path.

    When this module lives in `modules/` we prefer the repo root (parent of
    the package folder) to locate the project's `.env` file.
    """
    # Prefer explicit env_path if provided
    if env_path is not None:
        check = env_path
    else:
        # repo root is parent of the package directory
        repo_root = Path(__file__).parent.parent
        check = repo_root / ".env"

    if not check.exists():
        return None
    try:
        for line in check.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("DEALERS_URL="):
                _, val = line.split("=", 1)
                return val.strip()
    except Exception:
        return None
    return None


def construct_dealer_urls(
    input_json: Optional[str] = None,
    output_json: Optional[str] = None,
    template_url: Optional[str] = None,
):
    """Read postcode JSON, construct dealer URLs and write them to output JSON.

    This variant prefers a `data/` directory in the repository root when present
    (so callers can move data into `data/` without changing code).
    """
    project_root = Path(__file__).parent.parent
    data_dir = project_root / "data"

    input_path = Path(input_json) if input_json else (
        (data_dir / "uk_postcodes_1mi_nonoverlap.json")
        if (data_dir / "uk_postcodes_1mi_nonoverlap.json").exists()
        else (project_root / "uk_postcodes_1mi_nonoverlap.json")
    )
    output_path = Path(output_json) if output_json else (
        (data_dir / "dealer_urls.json")
        if (data_dir / "dealer_urls.json").exists()
        else (project_root / "dealer_urls.json")
    )

    if template_url is None:
        template_url = _read_env_dealers_url(project_root)
    if not template_url:
        # fallback
        template_url = (
            "https://www.autotrader.co.uk/cars/dealers/search?advertising-location=at_cars"
            "&forSale=on&metropolitan=maidenhead&postcode=*&radius=5&sort=distance&toOrder=on"
        )

    logger.info("Reading postcodes from: %s", input_path)
    with input_path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)

    urls: List[str] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        code = item.get("postcode") or item.get("code")
        if not code:
            continue
        # normalize (replace spaces with + to embed in query param)
        code = str(code).strip().replace(" ", "+")
        urls.append(template_url.replace("*", code))

    with output_path.open("w", encoding="utf-8") as fh:
        json.dump(urls, fh, ensure_ascii=False, indent=2)

    logger.info("Wrote %d urls to %s", len(urls), output_path)
    return output_path
