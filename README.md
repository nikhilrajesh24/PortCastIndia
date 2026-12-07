# PortCast India

Monthly multivariate cargo forecasting for India's 12 major ports. No user CSV upload, column mapping, API key or paid service is required.

## Automatic data flow
- GitHub Actions checks the Ministry of Ports, Shipping and Waterways (MoPSW) TRW archive daily.
- New official major-port monthly PDFs are downloaded and parsed.
- Only the report-month port-wise overseas/coastal cargo table is used. Annual charts, financial-year cumulative columns and non-major-port reports are excluded.
- The refresh is accepted only if all 12 major port authorities and both cargo categories are present (24 values). KDS/HDC are excluded as sub-units of SMP Kolkata.
- The source URL, report status and PDF SHA-256 are stored with each observation.
- The validated dataset is committed as CSV and a JSON feed. Streamlit fetches the JSON feed over HTTPS; users do not upload anything.

Source archive: https://shipmin.gov.in/publication/trw-publication

## Refresh status
- Automatic schedule is temporarily paused while the historic PDF parser is validated against the full archive.
- Manual trigger: GitHub → Actions → Refresh MoPSW monthly cargo data → Run workflow.
- Parser changes trigger an integration run. Re-enable the daily schedule only after a complete verified backfill.
- Cargo observations remain monthly and publication-lagged. Daily checks do not imply live vessel data.

## Setup
Deploy on Streamlit Community Cloud with main file path app.py. Ensure repository Settings → Actions → General → Workflow permissions allows read and write access to contents. No secrets are needed.

## Models
VAR (statistical), Random Forest (ML), and a feed-forward MLP neural network comparator. Evaluation uses expanding-window chronological backtesting. Total cargo is derived from overseas + coastal cargo. The app does not claim to forecast berth occupancy, vessel waiting times or congestion.
