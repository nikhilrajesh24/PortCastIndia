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


def _port_name_key(value):
    value=re.sub(r"^\s*\d{1,2}[.)]?\s*","",str(value or ""))
    value=re.sub(r"\bport\s+authority\b","",value,flags=re.I)
    return re.sub(r"[^a-z0-9]+"," ",value.lower()).strip()

_NORMALISED_PORT_ALIASES={
    _port_name_key(alias): canonical for alias,canonical in ALIASES.items()
}
_NORMALISED_PORT_ALIASES.update({
    "visakhapatna":"Visakhapatnam",
    "vishakhapatnam":"Visakhapatnam",
    "visakapatnam":"Visakhapatnam",
    "smp kolkata":"SMP Kolkata",
    "voc":"V.O. Chidambaranar",
    "v o c":"V.O. Chidambaranar",
})

def parse_monthly_table_text(text, month, table_format):
    """Parse port-labelled rows from the formal MoPSW PDF table page.

    Legacy Table-A (older reports) lists prior-month value/share, then the
    target-month value/share. Modern Table-1 lists prior-month value, then
    target-month value. Port labels, not numeric row coordinates, identify
    the authority; this avoids page numbers and wrapped row indices.
    """
    label=month.strftime("%B %Y")
    month_pattern=rf"\b{re.escape(month.strftime('%B'))}\s*,?\s*{month.year}\b"
    if not re.search(month_pattern,text,re.I):
        raise ValueError(f"{label}: target month is absent from the monthly table page")
    target_value_index=2 if table_format=="legacy" else 1
    records={}
    active_port=None
    pending_name=""

    for raw_line in text.splitlines():
        line=" ".join(raw_line.replace("\u00a0"," ").split()).strip()
        if not line:
            continue

        if re.match(r"^total(?:\s|$)",line,re.I):
            active_port=None
            pending_name=""
            continue

        if re.match(r"^(?:KDS|HDC)\b",line,re.I):
            active_port=None
            pending_name=""
            continue

        category=re.match(r"^(Overseas|Coastal)\b(.*)$",line,re.I)
        if category:
            if active_port is None:
                continue
            category_name=category.group(1).lower()
            numeric_tokens=re.findall(r"(?<![A-Za-z])[-+]?\d[\d,]*(?:\.\d+)?",category.group(2))
            if len(numeric_tokens)<=target_value_index:
                continue
            value=float(numeric_tokens[target_value_index].replace(",",""))
            key=(active_port,category_name)
            if key in records:
                previous=records[key]
                if abs(previous-value)<=0.01:
                    # Identical repeated text rows can occur when the PDF
                    # extraction engine overlaps table text objects. Ignore
                    # only exact repeats; contradictory values still fail.
                    continue
                raise ValueError(
                    f"{label}: conflicting repeated row for {key}: "
                    f"{previous} vs {value}; extracted line={line!r}"
                )
            if value<0:
                raise ValueError(f"{label}: negative value for {key}")
            records[key]=value
            continue

        candidate=re.sub(r"^\s*\d{1,2}[.)]?\s*","",line).strip()
        if not candidate or candidate.isdigit():
            continue

        if pending_name:
            combined_candidates=[pending_name+" "+candidate,pending_name+candidate]
            combined_keys=[_port_name_key(value) for value in combined_candidates]
            exact=next((key for key in combined_keys if key in _NORMALISED_PORT_ALIASES),None)
            if exact is not None:
                active_port=_NORMALISED_PORT_ALIASES[exact]
                pending_name=""
                continue
            partial=next((value for value,key in zip(combined_candidates,combined_keys)
                          if key and any(alias.startswith(key) for alias in _NORMALISED_PORT_ALIASES)),None)
            if partial is not None:
                pending_name=partial
                continue
            pending_name=""

        key=_port_name_key(candidate)
        if key in _NORMALISED_PORT_ALIASES:
            active_port=_NORMALISED_PORT_ALIASES[key]
            pending_name=""
            continue

        if key and any(alias.startswith(key) for alias in _NORMALISED_PORT_ALIASES):
            # Handle labels split across PDF text lines (e.g. "New" / "Mangalore").
            pending_name=candidate

    expected={(port,category) for port in PORTS for category in ("overseas","coastal")}
    if set(records)!=expected:
        missing=sorted(expected-set(records))
        raise ValueError(f"{label}: row-text parser found {len(records)}/24 values; missing={missing}")
    return records

def parse_pdf(content,month,url):
    label=month.strftime("%B %Y")
    with pdfplumber.open(io.BytesIO(content)) as pdf:
        for page in pdf.pages:
            page_text=page.extract_text() or ""
            modern=has_monthly_cargo_table(page_text)
            legacy=bool(re.search(
                r"TABLE\s*[-–]?\s*A\s*:\s*PORT\s*[-–]?\s*WISE\s+MONTHLY\s+CARGO\s+TRAFFIC\s+HANDLED",
                page_text,re.I
            ))
            if not (modern or legacy):
                continue
            if not re.search(
                rf"\b{re.escape(month.strftime('%B'))}\s*,?\s*{month.year}\b",
                page_text,re.I
            ):
                continue
            table_format="legacy" if legacy else "modern"
            title_match=re.search(
                r"TABLE\\s*[-–]?\\s*(?:A|1)\\s*:",
                page_text,re.I
            )
            table_text=page_text[title_match.start():] if title_match else page_text
            parsed=parse_monthly_table_text(table_text,month,table_format)
            scale=1000.0 if legacy else 1.0
            rows=[]
            for port in PORTS:
                overseas=parsed[(port,"overseas")]*scale
                coastal=parsed[(port,"coastal")]*scale
                rows.append({
                    "date":month.strftime("%Y-%m-%d"),
                    "port":port,
                    "overseas_cargo_tonnes":overseas,
                    "coastal_cargo_tonnes":coastal,
                    "total_cargo_tonnes":overseas+coastal,
                    "data_status":"Provisional/advance status stated in source PDF",
                    "source_report":url,
                })
            return pd.DataFrame(rows)
    raise ValueError(f"{label}: could not find and parse its formal monthly cargo table")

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
