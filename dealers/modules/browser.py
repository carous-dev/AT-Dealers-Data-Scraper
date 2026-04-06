from typing import List, Optional, Any, Dict
from pathlib import Path
import logging
import time
import random
import threading
import signal
import json
import csv

logger = logging.getLogger(__name__)


def _normalize_postcode_from_url(u: str) -> str:
    try:
        if not u or "postcode=" not in u:
            return ""
        p = u.split("postcode=", 1)[1]
        postcode = p.split("&", 1)[0]
        return postcode.replace("+", "")
    except Exception:
        return ""


def _update_query_param(url: str, key: str, value: str) -> str:
    from urllib.parse import urlparse, parse_qs, urlencode, urlunparse
    try:
        parsed = urlparse(url)
        qs = parse_qs(parsed.query, keep_blank_values=True)
        qs[key] = [str(value)]
        new_q = urlencode(qs, doseq=True)
        return urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, new_q, parsed.fragment))
    except Exception:
        sep = "&" if "?" in url else "?"
        return f"{url}{sep}{key}={value}"


def _find_contact_in_obj(obj: Any) -> Optional[Dict[str, Any]]:
    from typing import Any, Dict
    if obj is None:
        return None
    found: Dict[str, Any] = {}
    try:
        if isinstance(obj, dict):
            for k, v in obj.items():
                kl = str(k).lower()
                if any(tok in kl for tok in ("phone", "telephone", "mobile", "contact", "email", "address", "postcode", "post_code", "post code")):
                    found[k] = v
                else:
                    sub = _find_contact_in_obj(v)
                    if sub:
                        for sk, sv in sub.items():
                            if sk not in found:
                                found[sk] = sv
        elif isinstance(obj, list):
            for item in obj:
                sub = _find_contact_in_obj(item)
                if sub:
                    for sk, sv in sub.items():
                        if sk not in found:
                            found[sk] = sv
    except Exception:
        return None
    return found if found else None


def _extract_contact_from_payload(payload: Any) -> Optional[Dict[str, Any]]:
    if not payload:
        return None
    try:
        if isinstance(payload, dict):
            for root_key in ("data", "advert", "product", "result", "payload"):
                if root_key in payload and payload[root_key]:
                    sub = payload[root_key]
                    c = _find_contact_in_obj(sub)
                    if c:
                        return c
        return _find_contact_in_obj(payload)
    except Exception:
        return None


def _normalize_contact_for_csv(contact: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    try:
        if not contact:
            return out

        def pick(d: Dict[str, Any], *keys):
            for k in keys:
                if k in d and d.get(k) not in (None, ""):
                    return d.get(k)
            return None

        base: Dict[str, Any] = {}
        if isinstance(contact, dict):
            if isinstance(contact.get("contactDetails"), dict):
                base.update(contact.get("contactDetails") or {})
            if isinstance(contact.get("seller"), dict):
                seller = contact.get("seller") or {}
                if isinstance(seller.get("contact"), dict):
                    base.update(seller.get("contact") or {})
                if "id" in seller:
                    base.setdefault("advertiserId", seller.get("id"))
                if "name" in seller:
                    base.setdefault("advertiserName", seller.get("name"))
                if isinstance(seller.get("location"), dict):
                    loc = seller.get("location") or {}
                    base.setdefault("advertiserTown", loc.get("town") or loc.get("city"))
                    base.setdefault("advertiserCounty", loc.get("county"))
                    base.setdefault("advertiserPostcode", loc.get("postcode"))
            for k, v in contact.items():
                if k in ("contactDetails", "seller"):
                    continue
                if isinstance(v, dict):
                    for ck, cv in v.items():
                        base.setdefault(ck, cv)
                else:
                    base.setdefault(k, v)

        out["advertiserId"] = pick(base, "advertiserId", "advertiser_id", "id", "sellerId", "dealerId")
        out["advertiserName"] = pick(base, "advertiserName", "advertiser_name", "name", "sellerName")
        out["advertiserAddressOne"] = pick(base, "advertiserAddressOne", "address", "addressOne", "advertiser_address_one")
        out["advertiserTown"] = pick(base, "advertiserTown", "town", "city", "advertiser_town")
        out["advertiserCounty"] = pick(base, "advertiserCounty", "county", "region")
        out["advertiserPostcode"] = pick(base, "advertiserPostcode", "postcode", "postalCode", "post_code")
        out["email"] = pick(base, "email", "contactEmail", "contact_email", "salesEmail")
        out["phoneNumberOne"] = pick(base, "phoneNumberOne", "primaryPhoneNumber", "primaryPhone", "phone", "telephone", "phoneNumber")
        out["website"] = pick(base, "website", "url", "websiteUrl")
        out["overallReviewRating"] = pick(base, "overallReviewRating", "overall_review_rating", "rating")
        out["numberOfReviews"] = pick(base, "numberOfReviews", "number_of_reviews", "reviews", "reviewCount")

        for k in list(out.keys()):
            v = out.get(k)
            if v is None:
                out[k] = ""
            else:
                if not isinstance(v, str):
                    try:
                        out[k] = str(v)
                    except Exception:
                        out[k] = ""
    except Exception:
        return {}
    return out
