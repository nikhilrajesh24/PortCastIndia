"""Automatic MoPSW major-port cargo refresh; publish only validated port-months."""
from __future__ import annotations
import hashlib, io, json, re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, unquote
import pandas as pd
import pdfplumber
import requests
from bs4 import BeautifulSoup

ROOT=Path(__file__).resolve().parents[1]
DATA=ROOT/"data"; CSV=DATA/"portcast_data.csv"; API=DATA/"portcast_api.json"; LOG=DATA/"refresh_log.csv"
ARCHIVES=["https://shipmin.gov.in/publication/trw-publication","https://shipmin.gov.in/en/publication/trw-publication","https://shipmin.gov.in/division/archieve/transport-research"]
START=pd.Timestamp("2023-11-01")
PORTS=["Deendayal","Paradip","Visakhapatnam","Kamarajar","Chennai","V.O. Chidambaranar","Cochin","New Mangalore","Mormugao","Mumbai","JNPA","SMP Kolkata"]
ALIASES={"deendayal":"Deendayal","kandla":"Deendayal","paradip":"Paradip","visakhapatnam":"Visakhapatnam","vpa":"Visakhapatnam","vizag":"Visakhapatnam","kamarajar":"Kamarajar","ennore":"Kamarajar","chennai":"Chennai","v.o.c.":"V.O. Chidambaranar","v.o.c":"V.O. Chidambaranar","voc":"V.O. Chidambaranar","v.o. chidambaranar":"V.O. Chidambaranar","cochin":"Cochin","kochi":"Cochin","new mangalore":"New Mangalore","mormugao":"Mormugao","mumbai":"Mumbai","jnpa":"JNPA","jawaharlal nehru":"JNPA","smp kolkata":"SMP Kolkata"}
MONTHS={m.lower():i for i,m in enumerate(["January","February","March","April","May","June","July","August","September","October","November","December"],1)}

def month_from_text(text):
    m=re.search(r"\b(January|February|March|April|May|June|July|August|September|Septmber|October|November|December)\b\D{0,18}(20\d{2})",text,re.I)
    if not m:
        return None
    month_name = "september" if m.group(1).lower() == "septmber" else m.group(1).lower()
    return pd.Timestamp(int(m.group(2)),MONTHS[month_name],1)

def discover_reports(session,max_pages=20):
    found={}
    for archive in ARCHIVES:
        for page in range(max_pages):
            url=archive if page==0 else f"{archive}?page={page}"
            response=session.get(url,timeout=45)
            if response.status_code==404 and page: break
            response.raise_for_status()
            soup=BeautifulSoup(response.text,"html.parser"); seen=0
            for a in soup.find_all("a",href=True):
                href=urljoin(archive,a["href"])
                if not re.search(r"\.pdf(?:$|[?#])",href,re.I): continue
                row=a.find_parent("tr")
                title=" ".join((row.get_text(" ",strip=True) if row else a.get_text(" ",strip=True)).split())
                label=unquote(title+" "+href)
                if not re.search(r"major\s*ports?",label,re.I) or re.search(r"non.?major|minor|hindi",label,re.I): continue
                month=month_from_text(title) or month_from_text(unquote(href))
                if month is None or month<START: continue
                found.setdefault(month.strftime("%Y-%m"),{"month":month,"title":title,"url":href}); seen+=1
            if not seen and page>1: break
    return sorted(found.values(),key=lambda x:x["month"])

def has_monthly_cargo_table(text):
    # Text extraction can insert spaces around "Port-wise"; allow those variants.
    return bool(re.search(
        r"TABLE\s*[-–]?\s*1\s*:\s*Major\s+Port\s*[-–]?\s*wise\s+Monthly\s+Cargo\s*handled",
        text, re.I
    ))


def find_month_column(table, month):
    """Combine multi-row PDF headers and identify the report-month cargo value column."""
    label=month.strftime("%B")
    year=str(month.year)
    max_cols=max((len(row) for row in table[:10]),default=0)
    flattened=[]
    for col in range(max_cols):
        flattened.append(" ".join(
            " ".join(str(row[col] or "").replace("\n"," ").split())
            for row in table[:10] if col<len(row)
        ).lower())
    pattern=re.compile(rf"\b{re.escape(label)}\s*,?\s*{year}\s*\(([ap])\)",re.I)
    for index, header in enumerate(flattened):
        if pattern.search(header) and re.search(r"cargo\s*handled",header,re.I) and not re.search(r"percent\s*share",header,re.I):
            return index, ("Advance estimate" if pattern.search(header).group(1).lower()=="a" else "Provisional estimate")
    # Legacy TABLE-A November 2023 layout: multi-row header is flattened
    # inconsistently by some PDF extractors. Its published report-month data
    # column is fixed at zero-based index 5 (S.No, port, category, old month,
    # old-month share, report month).
    if re.search(r"TABLE\s*[-–]?\s*A", " ".join(flattened), re.I):
        for index, header in enumerate(flattened):
            if pattern.search(header):
                return index, ("Advance estimate" if pattern.search(header).group(1).lower()=="a" else "Provisional estimate")
        return 5, "Provisional estimate"
    return None, "Status not labelled"


def parse_pdf(content,month,url):
    label=month.strftime("%B %Y")
    records={}
    status="Status not labelled"
    with pdfplumber.open(io.BytesIO(content)) as pdf:
        full="\n".join(page.extract_text() or "" for page in pdf.pages)
        modern=has_monthly_cargo_table(full)
        legacy=bool(re.search(r"TABLE\s*[-–]?\s*A\s*:\s*PORT\s*[-–]?\s*WISE\s+MONTHLY\s+CARGO\s+TRAFFIC\s+HANDLED",full,re.I))
        if not (modern or legacy):
            raise ValueError(f"{label}: expected monthly major-port table missing")
        scale=1000.0 if re.search(r"in\s*['’]?000['’]?\s*tonnes",full,re.I) else 1.0

        # Important: earlier report pages contain charts/tables with the same
        # month label. Select the page that explicitly contains the formal
        # Table-1/Table-A title, not the first table with a matching month.
        selected_tables=[]
        for page_number,page in enumerate(pdf.pages):
            page_text=page.extract_text() or ""
            has_target_title=has_monthly_cargo_table(page_text) or bool(
                re.search(r"TABLE\s*[-–]?\s*A\s*:\s*PORT\s*[-–]?\s*WISE\s+MONTHLY\s+CARGO\s+TRAFFIC\s+HANDLED",page_text,re.I)
            )
            if has_target_title:
                selected_tables.extend(page.extract_tables() or [])
        if not selected_tables:
            raise ValueError(f"{label}: formal Table-1 page found in text but its table could not be extracted")

        selected=None
        month_col=None
        for table in selected_tables:
            found_col,found_status=find_month_column(table,month)
            if found_col is not None:
                selected=table
                month_col=found_col
                status=found_status
                break
        if selected is None:
            raise ValueError(f"{label}: report-month Cargo handled column not found on the formal monthly table page")

        # The source table's first three columns are S.No., port, and cargo
        # category. Detect category text directly to tolerate PDF cell merges.
        active_port=None
        for row in selected:
            cells=[" ".join(str(value or "").replace("\n"," ").split()).strip() for value in row]
            cat_index=next((i for i,value in enumerate(cells[:5]) if value.lower() in {"overseas","coastal"}),None)
            if cat_index is None:
                continue
            category=cells[cat_index].lower()
            leading_cells=[value.strip().lower() for value in cells[:cat_index]]
            # The last row block in both report formats is an all-ports
            # aggregate. It may have a blank port cell, so explicitly clear
            # the prior active port rather than attributing the aggregate to it.
            if any(re.fullmatch(r"total",value) for value in leading_cells):
                active_port=None
                continue
            port_cell=cells[1].strip().lower() if len(cells)>1 else ""
            port_key=re.sub(r"\s+port(?:\s+authority)?$","",port_cell)
            if port_key in {"kds","hdc"}:
                active_port=None
            elif port_key in ALIASES:
                active_port=ALIASES[port_key]
            elif port_cell and port_key not in {"","name of ports"} and not re.fullmatch(r"\(?\d+\)?",port_key):
                active_port=None
            if active_port is None:
                continue
            if len(cells)<=month_col:
                continue
            token=cells[month_col].replace(",","").strip()
            if not re.fullmatch(r"-?\d+(?:\.\d+)?",token):
                continue
            key=(active_port,category)
            value=float(token)*scale
            if key in records:
                # Some PDF text/table extractors duplicate a row when a
                # page has merged cells. Ignore only an exact duplicate;
                # never resolve conflicting values by taking first/last.
                if abs(records[key]-value) <= 0.01:
                    continue
                raise ValueError(
                    f"{label}: conflicting duplicate {key}: "
                    f"{records[key]} vs {value} tonnes"
                )
            records[key]=value

    expected={(port,cat) for port in PORTS for cat in ("overseas","coastal")}
    if set(records)!=expected:
        missing=sorted(expected-set(records))
        raise ValueError(f"{label}: parsed {len(records)}/24 monthly values on Table-1 page; missing={missing}")
    rows=[]
    for port in PORTS:
        overseas=records[(port,"overseas")]
        coastal=records[(port,"coastal")]
        if overseas<0 or coastal<0:
            raise ValueError(f"{label}: negative cargo value for {port}")
        rows.append({
            "date":month.strftime("%Y-%m-%d"),
            "port":port,
            "overseas_cargo_tonnes":overseas,
            "coastal_cargo_tonnes":coastal,
            "total_cargo_tonnes":overseas+coastal,
            "data_status":status,
            "source_report":url,
        })
    return pd.DataFrame(rows)

def refresh():
    DATA.mkdir(parents=True,exist_ok=True)
    s=requests.Session(); s.headers.update({"User-Agent":"PortCastIndia/1.0 public-data refresh"})
    reports=discover_reports(s)
    if not reports: raise RuntimeError("No official major-port monthly reports discovered")
    old=pd.read_csv(CSV) if CSV.exists() else pd.DataFrame()
    old_months=set(pd.to_datetime(old.date).dt.to_period("M").astype(str)) if not old.empty else set()
    old_hashes={}
    if not old.empty and "source_sha256" in old.columns:
        old_hashes=old.groupby(pd.to_datetime(old.date).dt.to_period("M")).source_sha256.first().to_dict()
    latest=max(x["month"] for x in reports); revision_start=latest-pd.DateOffset(months=2)
    additions=[]; logs=[]
    for report in reports:
        key=report["month"].strftime("%Y-%m")
        if key in old_months and report["month"]<revision_start: continue
        res=s.get(report["url"],timeout=90); res.raise_for_status()
        if not res.content.startswith(b"%PDF"): raise ValueError(f"{key}: download was not a PDF")
        digest=hashlib.sha256(res.content).hexdigest()
        if key in old_months and old_hashes.get(pd.Period(key,freq="M"))==digest: continue
        frame=parse_pdf(res.content,report["month"],report["url"]); frame["source_sha256"]=digest
        additions.append(frame)
        logs.append({"month":key,"title":report["title"],"url":report["url"],"sha256":digest,"rows_parsed":len(frame),"refreshed_at_utc":datetime.now(timezone.utc).isoformat(),"status":"validated"})
    if not additions:
        print("No new or revised reports; data feed unchanged."); return 0
    combined=pd.concat([old,*additions],ignore_index=True) if not old.empty else pd.concat(additions,ignore_index=True)
    combined["date"]=pd.to_datetime(combined.date).dt.to_period("M").dt.to_timestamp().dt.strftime("%Y-%m-%d")
    combined=combined.drop_duplicates(["date","port"],keep="last").sort_values(["date","port"])
    for frame in additions:
        month=frame.date.iloc[0]; group=combined[combined.date==month]
        if len(group)!=12 or group.port.nunique()!=12: raise ValueError(f"{month}: refusing incomplete month")
    payload={"api_version":"1.0","source_name":"MoPSW TRW monthly major-port cargo reports","source_archive_url":ARCHIVES[0],"generated_at_utc":datetime.now(timezone.utc).isoformat(),"latest_report_month":pd.to_datetime(combined.date).max().strftime("%Y-%m"),"record_count":int(len(combined)),"ports":PORTS,"units":"tonnes","records":json.loads(combined.to_json(orient="records",date_format="iso"))}
    prior=pd.read_csv(LOG) if LOG.exists() else pd.DataFrame()
    all_logs=pd.concat([prior,pd.DataFrame(logs)],ignore_index=True).drop_duplicates("month",keep="last")
    combined.to_csv(CSV,index=False)
    API.write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding="utf-8")
    all_logs.to_csv(LOG,index=False)
    print(f"Published {len(additions)} changed report(s); {len(combined)} monthly port rows.")
    return len(additions)

if __name__=="__main__": refresh()
