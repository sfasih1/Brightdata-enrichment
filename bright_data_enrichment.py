#!/usr/bin/env python3
"""
Bright Data Lead Enrichment CLI

This script triggers a Bright Data Data Collector for person/company lookups,
polls for results, and enriches a CSV of leads. It supports:
- Single lookup via CLI args
- Batch enrichment from a CSV (adds bd_* columns)

Assumptions:
- You already have a Bright Data Data Collector configured to accept inputs
  like name/company/domain/email and return person/company data.
- API endpoints used are Bright Data's Data Collector Automation (DCA) API.
  Endpoints are inferred from public examples and may evolve:
    - Trigger: https://api.brightdata.com/dca/trigger?collector={COLLECTOR_ID}
    - Results: https://api.brightdata.com/dca/get_collected_items?request_id={REQUEST_ID}&format=json

Configuration:
- BRIGHT_DATA_API_TOKEN: Your Bright Data API token (required)
- BRIGHT_DATA_COLLECTOR_ID: Default collector to use (optional, can be passed via CLI)
- BRIGHT_DATA_TIMEOUT_SECONDS: Poll timeout for results (optional, default 300)
- BRIGHT_DATA_POLL_INTERVAL: Poll interval seconds (optional, default 5)

Usage examples (PowerShell):
  # Single lookup
  python .\bright_data_enrichment.py lookup --name "Jane Doe" --company "Acme Inc" --collector-id "col_123"

  # Batch enrich a CSV
  python .\bright_data_enrichment.py enrich-csv --input .\sample_leads.csv --output .\enriched.csv --collector-id "col_123"

Notes:
- Map the input payload (build_collector_input) to match your collector's expected schema.
- Adjust merge behavior in merge_enrichment to fit your output field needs.
"""
from __future__ import annotations

import os
import time
import json
import csv
import argparse
from typing import Any, Dict, List, Optional

try:
    # Allow optional .env without hard dependency
    from dotenv import load_dotenv  # type: ignore
    load_dotenv()
except Exception:
    pass

import requests

DEFAULT_TRIGGER_URL_TMPL = "https://api.brightdata.com/dca/trigger?collector={collector_id}"
DEFAULT_RESULTS_URL_TMPL = (
    "https://api.brightdata.com/dca/get_collected_items?request_id={request_id}&format=json"
)


class BrightDataError(Exception):
    pass


class BrightDataClient:
    def __init__(
        self,
        api_token: str,
        collector_id: Optional[str] = None,
        trigger_url_tmpl: Optional[str] = None,
        results_url_tmpl: Optional[str] = None,
        session: Optional[requests.Session] = None,
    ) -> None:
        if not api_token:
            raise ValueError("api_token is required")
        self.api_token = api_token
        self.collector_id = collector_id
        self.trigger_url_tmpl = trigger_url_tmpl or DEFAULT_TRIGGER_URL_TMPL
        self.results_url_tmpl = results_url_tmpl or DEFAULT_RESULTS_URL_TMPL
        self.session = session or requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {self.api_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        })

    def trigger(self, input_payload: Dict[str, Any], collector_id: Optional[str] = None) -> str:
        cid = collector_id or self.collector_id
        if not cid:
            raise ValueError("collector_id is required (env or CLI)")
        url = self.trigger_url_tmpl.format(collector_id=cid)
        try:
            resp = self.session.post(url, data=json.dumps(input_payload), timeout=60)
        except requests.RequestException as e:
            raise BrightDataError(f"Failed to call trigger endpoint: {e}") from e
        if resp.status_code == 401:
            raise BrightDataError("Unauthorized: Check BRIGHT_DATA_API_TOKEN")
        if resp.status_code == 404:
            raise BrightDataError("Collector not found: Check COLLECTOR_ID")
        if resp.status_code == 429:
            raise BrightDataError("Rate limited by Bright Data. Try again later.")
        if not resp.ok:
            raise BrightDataError(f"Trigger failed ({resp.status_code}): {resp.text}")
        data = safe_json(resp)
        # Accept either 'request_id' or 'collection_id'
        req_id = data.get("request_id") or data.get("collection_id")
        if not req_id:
            raise BrightDataError(f"Unexpected trigger response: {data}")
        return str(req_id)

    def get_results(self, request_id: str) -> List[Dict[str, Any]]:
        url = self.results_url_tmpl.format(request_id=request_id)
        try:
            resp = self.session.get(url, timeout=60)
        except requests.RequestException as e:
            raise BrightDataError(f"Failed to get results: {e}") from e
        if resp.status_code == 429:
            # Caller should backoff and retry
            raise BrightDataError("Rate limited while fetching results")
        if not resp.ok:
            raise BrightDataError(f"Results fetch failed ({resp.status_code}): {resp.text}")
        data = safe_json(resp)
        # Normalize common shapes: list or { items: [...] }
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            if "items" in data and isinstance(data["items"], list):
                return data["items"]
            # Some collectors return { result: {...} }
            if "result" in data and isinstance(data["result"], dict):
                return [data["result"]]
        # Fallback: nothing
        return []

    def poll_results(
        self,
        request_id: str,
        timeout_seconds: int = 300,
        poll_interval: int = 5,
        require_non_empty: bool = False,
    ) -> List[Dict[str, Any]]:
        deadline = time.time() + timeout_seconds
        last_error: Optional[Exception] = None
        while time.time() < deadline:
            try:
                items = self.get_results(request_id)
                if items:
                    return items
                if not require_non_empty:
                    # Return immediately if we don't require data
                    return items
            except BrightDataError as e:
                last_error = e
                # Backoff on 429 or transient errors
            time.sleep(max(1, poll_interval))
        if last_error:
            raise BrightDataError(f"Polling failed: {last_error}")
        raise BrightDataError("Polling timed out without results")


def safe_json(resp: requests.Response) -> Any:
    try:
        return resp.json()
    except Exception:
        # As a fallback, try to parse text as JSON array/object
        txt = resp.text.strip()
        try:
            return json.loads(txt)
        except Exception:
            return {"raw": txt}


def _get_first_nonempty(d: Dict[str, Any], keys: List[str]) -> Optional[str]:
    for k in keys:
        if k in d and str(d[k]).strip():
            return str(d[k]).strip()
    # case-insensitive fallback
    lower = {str(k).lower(): v for k, v in d.items()}
    for k in keys:
        lk = str(k).lower()
        if lk in lower and str(lower[lk]).strip():
            return str(lower[lk]).strip()
    return None


def build_collector_input(row_or_args: Dict[str, Any]) -> Dict[str, Any]:
    """
    Map your input fields to the collector's expected schema.
    Adjust this to match your Bright Data collector's input configuration.
    """
    payload: Dict[str, Any] = {}
    # Common lead fields (direct)
    name = _get_first_nonempty(row_or_args, ["name"]) or None
    company = _get_first_nonempty(row_or_args, ["company", "organization", "Organisation"]) or None
    email = _get_first_nonempty(row_or_args, ["email", "email address"]) or None
    domain = _get_first_nonempty(row_or_args, ["domain"]) or None

    # Form-fill support: derive name and domain if missing
    if not name:
        first = _get_first_nonempty(row_or_args, ["first name", "firstname", "first"])
        last = _get_first_nonempty(row_or_args, ["last name", "lastname", "last", "surname"])
        if first and last:
            name = f"{first} {last}"
        elif first:
            name = first
        elif last:
            name = last

    if not domain and email and "@" in email:
        try:
            domain = email.split("@", 1)[1].strip()
        except Exception:
            domain = None

    if name:
        payload["name"] = name
    if company:
        payload["company"] = company
    if domain:
        payload["domain"] = domain
    if email:
        payload["email"] = email
    # Add pass-through original row for reference if useful
    # payload["__original__"] = row_or_args
    return payload


def merge_enrichment(
    original: Dict[str, Any],
    enrichment_items: List[Dict[str, Any]],
    prefix: str = "bd_",
) -> Dict[str, Any]:
    """
    Merge the first enrichment result into the original row using prefixed keys.
    Customize this function to suit your output requirements.
    """
    result = dict(original)
    if not enrichment_items:
        result[f"{prefix}found"] = False
        return result
    first = enrichment_items[0]
    result[f"{prefix}found"] = True
    # Flatten first-level dict fields
    for k, v in first.items():
        # Avoid clobbering common CSV columns
        key = f"{prefix}{k}"
        # Convert lists/dicts to JSON strings for CSV safety
        if isinstance(v, (list, dict)):
            result[key] = json.dumps(v, ensure_ascii=False)
        else:
            result[key] = v
    return result


def do_lookup(args: argparse.Namespace) -> int:
    api_token = (os.getenv("BRIGHT_DATA_API_TOKEN") or os.getenv("API_TOKEN") or "").strip()
    collector_id = args.collector_id or os.getenv("BRIGHT_DATA_COLLECTOR_ID")
    if not api_token:
        print("ERROR: Set BRIGHT_DATA_API_TOKEN in your environment or .env file.")
        return 2
    client = BrightDataClient(api_token=api_token, collector_id=collector_id)

    input_payload = build_collector_input({
        "name": args.name,
        "company": args.company,
        "domain": args.domain,
        "email": args.email,
    })
    if not input_payload:
        print("ERROR: Provide at least one of --name/--company/--domain/--email")
        return 2

    timeout_s = int(os.getenv("BRIGHT_DATA_TIMEOUT_SECONDS", str(args.timeout)))
    poll_interval = int(os.getenv("BRIGHT_DATA_POLL_INTERVAL", str(args.interval)))

    try:
        request_id = client.trigger(input_payload=input_payload, collector_id=collector_id)
        items = client.poll_results(
            request_id=request_id,
            timeout_seconds=timeout_s,
            poll_interval=poll_interval,
            require_non_empty=True,
        )
    except BrightDataError as e:
        print(f"ERROR: {e}")
        return 1

    print(json.dumps({"request_id": request_id, "items": items}, ensure_ascii=False, indent=2))
    return 0


def do_enrich_csv(args: argparse.Namespace) -> int:
    api_token = (os.getenv("BRIGHT_DATA_API_TOKEN") or os.getenv("API_TOKEN") or "").strip()
    collector_id = args.collector_id or os.getenv("BRIGHT_DATA_COLLECTOR_ID")
    if not api_token:
        print("ERROR: Set BRIGHT_DATA_API_TOKEN in your environment or .env file.")
        return 2
    client = BrightDataClient(api_token=api_token, collector_id=collector_id)

    timeout_s = int(os.getenv("BRIGHT_DATA_TIMEOUT_SECONDS", str(args.timeout)))
    poll_interval = int(os.getenv("BRIGHT_DATA_POLL_INTERVAL", str(args.interval)))

    input_path = args.input
    output_path = args.output

    if not os.path.exists(input_path):
        print(f"ERROR: Input CSV not found: {input_path}")
        return 2

    with open(input_path, newline="", encoding="utf-8") as f_in:
        reader = csv.DictReader(f_in)
        rows = list(reader)

    enriched_rows: List[Dict[str, Any]] = []
    for idx, row in enumerate(rows, start=1):
        payload = build_collector_input(row)
        if not payload:
            # If row lacks expected fields, just pass through with bd_found=False
            enriched_rows.append(merge_enrichment(row, []))
            continue
        try:
            request_id = client.trigger(input_payload=payload, collector_id=collector_id)
            items = client.poll_results(
                request_id=request_id,
                timeout_seconds=timeout_s,
                poll_interval=poll_interval,
                require_non_empty=False,
            )
            enriched_rows.append(merge_enrichment(row, items))
        except BrightDataError as e:
            # Record error on row and continue
            bad = dict(row)
            bad["bd_error"] = str(e)
            bad["bd_found"] = False
            enriched_rows.append(bad)
        if args.slowdown and args.slowdown > 0:
            time.sleep(args.slowdown)

    # Compute union of all keys for header
    all_keys = set()
    for r in enriched_rows:
        all_keys.update(r.keys())
    fieldnames = list(reader.fieldnames or [])
    # Append new keys in stable order, excluding existing
    for k in sorted(all_keys):
        if k not in fieldnames:
            fieldnames.append(k)

    with open(output_path, "w", newline="", encoding="utf-8") as f_out:
        writer = csv.DictWriter(f_out, fieldnames=fieldnames)
        writer.writeheader()
        for r in enriched_rows:
            writer.writerow(r)

    print(f"Wrote enriched CSV: {output_path} ({len(enriched_rows)} rows)")
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Bright Data Lead Enrichment CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    # Common arguments
    def add_common(a: argparse.ArgumentParser) -> None:
        a.add_argument(
            "--collector-id",
            help="Bright Data collector ID (overrides BRIGHT_DATA_COLLECTOR_ID)",
        )
        a.add_argument(
            "--timeout",
            type=int,
            default=300,
            help="Polling timeout seconds (default 300 or BRIGHT_DATA_TIMEOUT_SECONDS)",
        )
        a.add_argument(
            "--interval",
            type=int,
            default=5,
            help="Polling interval seconds (default 5 or BRIGHT_DATA_POLL_INTERVAL)",
        )

    # lookup command
    p1 = sub.add_parser("lookup", help="Lookup a single person/company")
    p1.add_argument("--name", help="Full name", required=False)
    p1.add_argument("--company", help="Company name", required=False)
    p1.add_argument("--domain", help="Company domain", required=False)
    p1.add_argument("--email", help="Email address", required=False)
    add_common(p1)
    p1.set_defaults(func=do_lookup)

    # enrich-csv command
    p2 = sub.add_parser("enrich-csv", help="Enrich a CSV of leads")
    p2.add_argument("--input", required=True, help="Path to input CSV")
    p2.add_argument("--output", required=True, help="Path to output CSV")
    p2.add_argument(
        "--slowdown",
        type=float,
        default=0.0,
        help="Optional sleep seconds between rows to be gentle on rate limits",
    )
    add_common(p2)
    p2.set_defaults(func=do_enrich_csv)

    return p


def main() -> int:
    parser = build_arg_parser()
    args = parser.parse_args()
    func = getattr(args, "func", None)
    if not func:
        parser.print_help()
        return 2
    return int(func(args))


if __name__ == "__main__":
    raise SystemExit(main())
