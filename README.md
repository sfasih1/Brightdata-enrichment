# Bright Data Lead Enrichment CLI

A small Python utility to trigger a Bright Data Data Collector for person/company lookups, poll for results, and enrich a CSV of leads.

## What this does
- Single lookup: provide name/company/domain/email and get back JSON results.
- Batch enrich: read an input CSV, call the collector per-row, and write an output CSV with `bd_*` fields from the first result.

## Requirements
- Python 3.9+
- A Bright Data account with a Data Collector set up for your desired source(s) (e.g., LinkedIn, company pages, etc.)
- Your Bright Data API token
- The Collector ID you want to use

## Install
```powershell
# From the Bright-Data folder
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Configure
Copy `.env.example` to `.env` and fill in your values:
```ini
BRIGHT_DATA_API_TOKEN=your_api_token_here
BRIGHT_DATA_COLLECTOR_ID=your_collector_id_here
# Optional
# BRIGHT_DATA_TIMEOUT_SECONDS=300
# BRIGHT_DATA_POLL_INTERVAL=5
```

Ensure your collector expects the input fields you can provide (e.g., name/company/domain/email). The script supports typical website form-fill fields out of the box and maps them to the collector inputs. If your collector uses different keys, update `build_collector_input` in `bright_data_enrichment.py` accordingly.

## Usage
Activate your virtual environment first:
```powershell
.\.venv\Scripts\Activate.ps1
```

### Single lookup
```powershell
python .\bright_data_enrichment.py lookup --name "Jane Doe" --company "Acme Inc" --collector-id "col_123"
```
- You can omit `--collector-id` if `BRIGHT_DATA_COLLECTOR_ID` is set in `.env`.
- Output is printed as JSON.


### Batch enrich a CSV
```powershell
python .\bright_data_enrichment.py enrich-csv --input .\sample_leads.csv --output .\enriched.csv --collector-id "col_123"
```
- Adds fields with `bd_` prefix from the first result row returned by your collector.
- Use `--slowdown 1.0` to sleep 1s between rows if you hit rate limits.


### Supported input fields (form-fill style)
These input columns (case-insensitive) are recognized and mapped:
- Name: `name` OR constructed from `First Name` + `Last Name`
- Company: `company`, `Organization`
- Email: `email`, `Email Address`
- Domain: `domain` OR inferred from the email's domain part

Example in `sample_leads.csv`:
```
Organization,First Name,Last Name,Email Address,Phone,State,Zip Code,Product Cloud,Primary Line of Business,Product of Interest,Demo Date,Demo Time,Demo Time Zone,Lead Details URL
Ursula Robinson,Sharon,Stafford,sharon@abetterucounseling.com,5132948330,OH,45246,,Physician,Claims Management Pro,2025-10-28,10:00,America/New_York,https://example.com/salesforce/lead/123
```

## How it works
- Data Collector Automation (DCA) API:
  - `POST https://api.brightdata.com/dca/trigger?collector={COLLECTOR_ID}` with JSON body built from your lead fields (see `build_collector_input`).
- Polls for results:
  - `GET https://api.brightdata.com/dca/get_collected_items?request_id={REQUEST_ID}&format=json`
- Merges the first result item into the original row with `bd_*` keys (customize in `merge_enrichment`).

> Note: Exact API responses may vary by collector. Adjust the mapping/merge functions to align with your collector's schema.

## Troubleshooting
- `Unauthorized`: Check `BRIGHT_DATA_API_TOKEN`.
- `Collector not found`: Verify `BRIGHT_DATA_COLLECTOR_ID`.
- Empty results: Confirm your collector input mapping and try widening inputs (domain/company/name) or increasing timeout.
- Rate limits (429): Add `--slowdown`, increase polling interval, or try later.

## Next steps (optional)
- Add retries/backoff per-row when rate limited.
- Support multiple collectors by name mapping.
- Persist detailed logs per request.
