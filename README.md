# PortCast India — Streamlit app

## Run locally
```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
pip install -r requirements.txt
streamlit run app.py
```

## Deploy free on Streamlit Community Cloud
1. Create a GitHub repository and upload `app.py`, `requirements.txt`, and this README.
2. Open Streamlit Community Cloud and connect the repository.
3. Set the main file path to `app.py`.
4. Deploy. No API key or paid service is required.

## Input CSV
Required columns:
- `date` — YYYY-MM-DD (monthly timestamp)
- `port`
- `overseas_cargo_tonnes`
- `coastal_cargo_tonnes`

Optional:
- `total_cargo_tonnes` — if absent, calculated as overseas + coastal
- `data_status` — provisional / advance estimate / final / unspecified
- `source_report` — report title or source URL

One row per port per month. Use tonnes consistently. The app flags duplicate port-month rows, missing values, negative values, and discrepancies between reported total and component sum.

## Model design
- VAR: joint statistical model across the overseas/coastal cargo series.
- Random Forest: pooled multi-output ML using lagged values of every selected series and calendar seasonality.
- Chronological expanding-window backtesting; no random train/test split.
- Forecast total cargo is derived as forecast overseas + forecast coastal.
- The app intentionally blocks training when the selected monthly panel has missing observations or insufficient history.

## Important
This is the Streamlit application layer. It does not claim that the Ministry PDF archive has already been exhaustively extracted. Upload a complete, audited monthly panel before model evaluation. No seed or illustrative values are included as real observations.
