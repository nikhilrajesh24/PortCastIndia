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
ARCHIVES=["https://shipmin.gov.in/publication/trw-publication","https://shipmin.gov.in/en/publication/trw-publication"]
START=pd.Timestamp("2023-11-01")
PORTS=["Deendayal","Paradip","Visakhapatnam","Kamarajar","Chennai","V.O. Chidambaranar","Cochin","New Mangalore","Mormugao","Mumbai","JNPA","SMP Kolkata"]
ALIASES={"deendayal":"Deendayal","kandla":"Deendayal","paradip":"Paradip","visakhapatnam":"Visakhapatnam","vpa":"Visakhapatnam","vizag":"Visakhapatnam","kamarajar":"Kamarajar","ennore":"Kamarajar","chennai":"Chennai","v.o.c.":"V.O. Chidambaranar","v.o.c":"V.O. Chidambaranar","voc":"V.O. Chidambaranar","v.o. chidambaranar":"V.O. Chidambaranar","cochin":"Cochin","kochi":"Cochin","new mangalore":"New Mangalore","mormugao":"Mormugao","mumbai":"Mumbai","jnpa":"JNPA","jawaharlal nehru":"JNPA","smp kolkata":"SMP Kolkata"}
MONTHS={m.lower():i for i,m in enumerate(["January","February","March","April","May","June","July","August","September","October","November","December"],1)}

def month_from_text(text):
    m=re.search(r"\b(January|February|March|April|May|June|July|August|September|October|November|December)\b\D{0,18}(20\d{2})",text,re.I)
    return pd.Timestamp(int(m.group(2)),MONTHS[m.group(1).lower()],1) if m else None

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

def parse_pdf(content,month,url):
    label=month.strftime("%B %Y"); values={}; status="Status not labelled"
    with pdfplumber.open(io.BytesIO(content)) as pdf:
        full="\n".join(p.extract_text() or "" for p in pdf.pages)
        modern=bool(re.search(r"TABLE\s*[-–]?\s*1\s*:\s*Major Port-wise Monthly Cargo handled",full,re.I))
        legacy=bool(re.search(r"TABLE\s*[-–]?\s*A\s*:\s*PORT-WISE MONTHLY CARGO TRAFFIC HANDLED",full,re.I))
        if not (modern or legacy): raise ValueError(f"{label}: expected monthly port table missing")
        scale=1000.0 if re.search(r"in\s*['’]?000['’]?\s*tonnes",full,re.I) else 1.0
        tables=[]
        for p in pdf.pages: tables.extend(p.extract_tables() or [])
        selected=None; mcol=None; ccol=2
        for table in tables:
            for row in table[:10]:
                cells=[" ".join(str(x or "").replace("\n"," ").split()) for x in row]
                for i,cell in enumerate(cells):
                    match=re.search(rf"\b{re.escape(label)}\s*\(([AP])\).*Cargo handled",cell,re.I)
                    if match:
                        selected=table; mcol=i
                        status="Advance estimate" if match.group(1).upper()=="A" else "Provisional estimate"
                        for j,h in enumerate(cells):
                            if re.search(r"category|cargo type",h,re.I): ccol=j
                        break
                if selected is not None: break
            if selected is not None: break
        if selected is None: raise ValueError(f"{label}: report-month column not found")
        active=None
        for row in selected:
            cells=[" ".join(str(x or "").replace("\n"," ").split()).strip() for x in row]
            if len(cells)<=max(mcol,ccol,1): continue
            cat=cells[ccol].lower()
            if cat not in {"overseas","coastal"}: continue
            port_cell=cells[1]
            if port_cell:
                key=port_cell.lower().strip()
                if key in {"kds","hdc"}: active=None
                elif key in ALIASES: active=ALIASES[key]
                elif key not in {"", "name of ports"}: active=None
            if active is None: continue
            num=cells[mcol].replace(",","").strip()
            if not re.fullmatch(r"-?\d+(?:\.\d+)?",num): continue
            pair=(active,cat)
            if pair in values: raise ValueError(f"{label}: duplicate row {pair}")
            values[pair]=float(num)*scale
    expected={(p,c) for p in PORTS for c in ("overseas","coastal")}
    if set(values)!=expected:
        raise ValueError(f"{label}: extracted {len(values)}/24 rows; missing={sorted(expected-set(values))}; unexpected={sorted(set(values)-expected)}")
    rows=[]
    for p in PORTS:
        o=values[(p,"overseas")]; c=values[(p,"coastal")]
        if min(o,c)<0: raise ValueError(f"{label}: negative cargo value for {p}")
        rows.append({"date":month.strftime("%Y-%m-%d"),"port":p,"overseas_cargo_tonnes":o,"coastal_cargo_tonnes":c,"total_cargo_tonnes":o+c,"data_status":status,"source_report":url})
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
