import io
import numpy as np
import pandas as pd
import streamlit as st
import plotly.express as px
import requests

st.set_page_config(page_title="PortCast India", page_icon="⚓", layout="wide")

REQUIRED = ["date", "port", "overseas_cargo_tonnes", "coastal_cargo_tonnes"]
OPTIONAL = ["total_cargo_tonnes", "data_status", "source_report"]
EXPECTED_PORTS = [
    "Deendayal", "Paradip", "Visakhapatnam", "Kamarajar", "Chennai",
    "V.O. Chidambaranar", "Cochin", "New Mangalore", "Mormugao", "Mumbai", "JNPA", "SMP Kolkata"
]

st.title("⚓ PortCast India")
st.caption("Automatic monthly data refresh and multivariate forecasting across India's 12 major ports")
st.info(
    "PortCast automatically retrieves its maintained data feed over HTTPS. GitHub Actions "
    "refreshes the feed from official Ministry monthly reports. No CSV upload, column "
    "mapping, API key or paid service is required."
)

DATA_API_URL = "https://raw.githubusercontent.com/nikhilrajesh24/PortCastIndia/main/data/portcast_api.json"
SOURCE_ARCHIVE_URL = "https://shipmin.gov.in/publication/trw-publication"

@st.cache_data(ttl=900, show_spinner=False)
def fetch_live_data(url):
    response = requests.get(url, timeout=25, headers={"User-Agent": "PortCastIndia/1.0"})
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or "records" not in payload:
        raise ValueError("The PortCast data feed returned an invalid JSON structure.")
    frame = pd.DataFrame(payload["records"])
    if frame.empty:
        raise ValueError("The automatic data feed has not completed its first refresh yet.")
    return frame, payload

def clean_data(raw):
    df = raw.copy()
    missing = [c for c in REQUIRED if c not in df.columns]
    if missing:
        raise ValueError(f"Missing required columns: {', '.join(missing)}")
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["port"] = df["port"].astype(str).str.strip()
    for c in ["overseas_cargo_tonnes", "coastal_cargo_tonnes"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    if "total_cargo_tonnes" in df.columns:
        df["total_cargo_tonnes"] = pd.to_numeric(df["total_cargo_tonnes"], errors="coerce")
    else:
        df["total_cargo_tonnes"] = df["overseas_cargo_tonnes"] + df["coastal_cargo_tonnes"]
    if "data_status" not in df.columns:
        df["data_status"] = "Unspecified"
    if "source_report" not in df.columns:
        df["source_report"] = ""
    df = df.dropna(subset=["date", "port"])
    df = df.sort_values(["port", "date"])
    return df

def audit_data(df):
    x = df.copy()
    x["component_sum"] = x["overseas_cargo_tonnes"] + x["coastal_cargo_tonnes"]
    x["component_difference"] = x["total_cargo_tonnes"] - x["component_sum"]
    dupes = x.duplicated(["date", "port"]).sum()
    invalid = x[["overseas_cargo_tonnes", "coastal_cargo_tonnes", "total_cargo_tonnes"]].isna().any(axis=1).sum()
    negatives = (x[["overseas_cargo_tonnes", "coastal_cargo_tonnes", "total_cargo_tonnes"]] < 0).any(axis=1).sum()
    mismatch = (x["component_difference"].abs() > 1).sum()
    return {
        "rows": len(x), "ports": x["port"].nunique(),
        "months": x["date"].dt.to_period("M").nunique(),
        "duplicates": int(dupes), "missing_values": int(invalid),
        "negative_values": int(negatives), "component_mismatches": int(mismatch)
    }, x

def completeness_table(df):
    out=[]
    for port, g in df.groupby("port"):
        g = g.sort_values("date")
        dates = pd.date_range(g.date.min().to_period("M").to_timestamp(),
                              g.date.max().to_period("M").to_timestamp(), freq="MS")
        observed = pd.DatetimeIndex(g.date.dt.to_period("M").dt.to_timestamp().unique())
        out.append({
            "Port": port,
            "Observations": len(observed),
            "First month": g.date.min().strftime("%Y-%m"),
            "Last month": g.date.max().strftime("%Y-%m"),
            "Expected months": len(dates),
            "Missing months": len(dates.difference(observed)),
            "Completeness %": round(100*len(observed)/len(dates), 1) if len(dates) else 0
        })
    return pd.DataFrame(out)

def make_panel(df, ports):
    use = df[df.port.isin(ports)].copy()
    use["date"] = use.date.dt.to_period("M").dt.to_timestamp()
    wide = use.pivot_table(index="date", columns="port",
        values=["overseas_cargo_tonnes", "coastal_cargo_tonnes"], aggfunc="last")
    wide.columns = [f"{a}__{b}" for a,b in wide.columns]
    wide = wide.sort_index().asfreq("MS")
    return wide

def score_metrics(y_true, y_pred):
    a=np.asarray(y_true, dtype=float).ravel()
    p=np.asarray(y_pred, dtype=float).ravel()
    mae=float(np.mean(np.abs(a-p)))
    rmse=float(np.sqrt(np.mean((a-p)**2)))
    denom=np.maximum((np.abs(a)+np.abs(p))/2, 1e-8)
    smape=float(np.mean(2*np.abs(a-p)/denom)*100)
    return mae,rmse,smape

def build_lagged(panel, lags=3):
    data = panel.copy()
    X=[]
    for lag in range(1,lags+1):
        shifted=data.shift(lag)
        shifted.columns=[f"{c}_lag{lag}" for c in shifted.columns]
        X.append(shifted)
    X=pd.concat(X,axis=1)
    # Month-of-year encoded as deterministic known-ahead features
    month=pd.DataFrame({
        "month_sin":np.sin(2*np.pi*data.index.month/12),
        "month_cos":np.cos(2*np.pi*data.index.month/12)
    },index=data.index)
    X=pd.concat([X,month],axis=1)
    return X, data

def recursive_rf_forecast(train, horizon, lags=3):
    from sklearn.ensemble import RandomForestRegressor
    X,y=build_lagged(train,lags)
    valid=X.notna().all(axis=1)
    Xtrain,ytrain=X.loc[valid],y.loc[valid]
    if len(Xtrain)<18:
        raise ValueError("Not enough training rows after lag creation for Random Forest.")
    model=RandomForestRegressor(n_estimators=300,min_samples_leaf=2,max_features=0.8,
                                random_state=42,n_jobs=-1)
    model.fit(Xtrain,ytrain)
    history=train.copy()
    preds=[]
    for step in range(horizon):
        next_date=history.index[-1]+pd.offsets.MonthBegin(1)
        row={}
        for lag in range(1,lags+1):
            for col in history.columns:
                row[f"{col}_lag{lag}"]=history[col].iloc[-lag]
        row["month_sin"]=np.sin(2*np.pi*next_date.month/12)
        row["month_cos"]=np.cos(2*np.pi*next_date.month/12)
        pred=pd.DataFrame([row],index=[next_date])[Xtrain.columns]
        yhat=pd.Series(model.predict(pred)[0],index=train.columns,name=next_date)
        preds.append(yhat)
        history.loc[next_date]=yhat
    return pd.DataFrame(preds), model

def recursive_var_forecast(train, horizon):
    from statsmodels.tsa.api import VAR
    # VAR needs complete observations and enough rows relative to dimensionality.
    model=VAR(train)
    maxlags=max(1,min(2, (len(train)-2)//(train.shape[1]+1)))
    fit=model.fit(maxlags=maxlags, ic=None, trend="ct")
    forecast=fit.forecast(train.values[-fit.k_ar:], steps=horizon)
    dates=pd.date_range(train.index[-1]+pd.offsets.MonthBegin(1), periods=horizon, freq="MS")
    return pd.DataFrame(forecast,index=dates,columns=train.columns), fit


def recursive_mlp_forecast(train, horizon, lags=3):
    """Multivariate feed-forward neural network on lagged panel observations."""
    from sklearn.neural_network import MLPRegressor
    from sklearn.preprocessing import StandardScaler
    from sklearn.pipeline import make_pipeline
    X,y=build_lagged(train,lags)
    valid=X.notna().all(axis=1)
    Xtrain,ytrain=X.loc[valid],y.loc[valid]
    if len(Xtrain)<30:
        raise ValueError("Not enough training rows after lag creation for the neural-network model.")
    model=make_pipeline(
        StandardScaler(),
        MLPRegressor(hidden_layer_sizes=(64,32), activation="relu",
                     solver="adam", alpha=0.01, learning_rate_init=0.001,
                     max_iter=700, early_stopping=True, validation_fraction=0.15,
                     random_state=42)
    )
    model.fit(Xtrain,ytrain)
    history=train.copy()
    preds=[]
    for step in range(horizon):
        next_date=history.index[-1]+pd.offsets.MonthBegin(1)
        row={}
        for lag in range(1,lags+1):
            for col in history.columns:
                row[f"{col}_lag{lag}"]=history[col].iloc[-lag]
        row["month_sin"]=np.sin(2*np.pi*next_date.month/12)
        row["month_cos"]=np.cos(2*np.pi*next_date.month/12)
        pred=pd.DataFrame([row],index=[next_date])[Xtrain.columns]
        yhat=pd.Series(model.predict(pred)[0],index=train.columns,name=next_date)
        preds.append(yhat)
        history.loc[next_date]=yhat
    return pd.DataFrame(preds), model

def evaluate_models(panel, horizon, test_months, lags):
    # Expanding-window rolling-origin evaluation. Every feature uses only data
    # available before the forecast origin; future actuals are used only as labels.
    from sklearn.ensemble import RandomForestRegressor
    n=len(panel)
    first_origin=n-test_months-horizon
    if first_origin < max(18, panel.shape[1]+5):
        raise ValueError("Insufficient history for the selected multivariate backtest.")
    results=[]
    pred_store={}
    origins=range(first_origin, n-horizon+1, max(1,horizon))
    for origin in origins:
        train=panel.iloc[:origin].dropna()
        actual=panel.iloc[origin:origin+horizon]
        if len(actual)<horizon or train.empty or actual.isna().any().any():
            continue
        for model_name, fn in [
            ("VAR", lambda: recursive_var_forecast(train,horizon)),
            ("Random Forest", lambda: recursive_rf_forecast(train,horizon,lags)),
            ("Neural Network (MLP)", lambda: recursive_mlp_forecast(train,horizon,lags))
        ]:
            try:
                pred,_=fn()
                # Align exact held-out dates
                pred=pred.reindex(actual.index)
                mae,rmse,smape=score_metrics(actual.values,pred.values)
                results.append({"Model":model_name,"Origin":train.index[-1].strftime("%Y-%m"),
                                "MAE":mae,"RMSE":rmse,"sMAPE %":smape})
                pred_store[(model_name,train.index[-1])]=(actual,pred)
            except Exception as e:
                results.append({"Model":model_name,"Origin":train.index[-1].strftime("%Y-%m"),
                                "MAE":np.nan,"RMSE":np.nan,"sMAPE %":np.nan,
                                "Note":str(e)[:180]})
    return pd.DataFrame(results), pred_store

with st.sidebar:
    st.header("Live data")
    st.caption("Source: MoPSW TRW monthly major-port reports")
    st.caption("Daily archive check; new observations are monthly")
    if st.button("Check for latest data"):
        fetch_live_data.clear()
        st.rerun()
    st.divider()
    st.header("Forecast settings")
    horizon=st.selectbox("Forecast horizon (months)",[1,2,3],index=0)
    lags=st.selectbox("ML lag window",[2,3,6,12],index=1)
    test_months=st.slider("Backtest window (months)",min_value=6,max_value=24,value=12,step=3)

try:
    raw, feed_meta = fetch_live_data(DATA_API_URL)
    df=clean_data(raw)
except requests.HTTPError:
    st.error("The automatic data feed is not available yet. The initial GitHub Actions refresh must complete successfully before forecasts can run.")
    st.caption(f"Feed URL: {DATA_API_URL}")
    st.caption(f"Source archive: {SOURCE_ARCHIVE_URL}")
    st.stop()
except Exception as e:
    st.error(f"Could not load automatic Ministry data: {e}")
    st.caption("Check the latest GitHub Actions refresh run for details.")
    st.stop()

st.caption(
    f"Latest processed report: {feed_meta.get('latest_report_month', 'unknown')} | "
    f"Generated UTC: {feed_meta.get('generated_at_utc', 'unknown')} | "
    f"Records: {feed_meta.get('record_count', len(df))}"
)

metrics, audited=audit_data(df)
c1,c2,c3,c4=st.columns(4)
c1.metric("Ports",metrics["ports"])
c2.metric("Months",metrics["months"])
c3.metric("Observations",metrics["rows"])
c4.metric("Duplicate port-months",metrics["duplicates"])

if metrics["duplicates"] or metrics["missing_values"] or metrics["negative_values"] or metrics["component_mismatches"]:
    st.warning("Data-quality issues detected. Review the audit before forecasting.")
else:
    st.success("Basic data-quality checks passed. This does not independently verify source accuracy.")

tabs=st.tabs(["Overview","Data audit","Model comparison","Forecast"])
with tabs[0]:
    st.subheader("Cargo trends")
    port_list=sorted(df.port.unique())
    selected=st.multiselect("Select ports",port_list,default=port_list[:min(4,len(port_list))])
    if selected:
        plot=df[df.port.isin(selected)].copy()
        fig=px.line(plot,x="date",y="total_cargo_tonnes",color="port",
                    title="Monthly total cargo handled (tonnes)")
        st.plotly_chart(fig,use_container_width=True)
        st.caption("Total cargo is displayed as reported or calculated from overseas + coastal cargo.")
    st.subheader("Latest available observation")
    latest=df.sort_values("date").groupby("port").tail(1)
    st.dataframe(latest[["port","date","overseas_cargo_tonnes","coastal_cargo_tonnes",
                         "total_cargo_tonnes","data_status"]].sort_values("port"),
                 use_container_width=True,hide_index=True)

with tabs[1]:
    st.subheader("Completeness by port")
    comp=completeness_table(df)
    st.dataframe(comp,use_container_width=True,hide_index=True)
    st.subheader("Validation checks")
    st.json(metrics)
    st.dataframe(audited.loc[audited["component_difference"].abs()>1,
                  ["date","port","total_cargo_tonnes","component_sum","component_difference"]],
                 use_container_width=True,hide_index=True)
    st.download_button("Download cleaned dataset",audited.to_csv(index=False).encode("utf-8"),
                       file_name="portcast_cleaned.csv",mime="text/csv")

with tabs[2]:
    st.subheader("Multivariate model comparison")
    min_obs= max(30, 2*len(df.port.unique())+12)
    st.caption("VAR is the multivariate statistical model. Random Forest is the multivariate ML model. MLP is a feed-forward neural network using lagged multivariate sequences (a compact DL comparator, not an LSTM).")
    ports_for_model=st.multiselect("Ports included in model",sorted(df.port.unique()),
                                   default=sorted(df.port.unique()))
    if st.button("Run chronological backtest",type="primary"):
        panel=make_panel(df,ports_for_model)
        # No silent interpolation: a complete monthly panel is required.
        if panel.isna().any().any():
            st.error("The selected panel has missing months or missing series values. Do not interpolate silently; complete or justify the data treatment first.")
        elif len(panel)<30:
            st.error(f"Only {len(panel)} continuous monthly observations. Need at least 30 for this prototype's model comparison; more is strongly preferred.")
        elif panel.shape[1] > max(2,(len(panel)-10)//3):
            st.error(f"Too many jointly modelled series ({panel.shape[1]}) for this history ({len(panel)} months). Select fewer ports or use a regularised/reduced-dimension model.")
        else:
            with st.spinner("Running expanding-window backtests..."):
                try:
                    results,_=evaluate_models(panel,horizon,test_months,lags)
                    st.session_state["backtest_results"]=results
                except Exception as e:
                    st.error(str(e))
    if "backtest_results" in st.session_state:
        res=st.session_state["backtest_results"]
        st.dataframe(res,use_container_width=True,hide_index=True)
        valid=res.dropna(subset=["RMSE"])
        if not valid.empty:
            summary=valid.groupby("Model")[["MAE","RMSE","sMAPE %"]].mean().reset_index().sort_values("RMSE")
            st.subheader("Average backtest performance")
            st.dataframe(summary,use_container_width=True,hide_index=True)
            st.bar_chart(summary.set_index("Model")["RMSE"])
            st.caption("Lower is better. Metrics are pooled across all selected ports and forecast origins. Compare like-for-like periods.")
with tabs[3]:
    st.subheader("Generate next-month cargo forecast")
    selected_ports=st.multiselect("Forecast ports",sorted(df.port.unique()),
                                  default=sorted(df.port.unique())[:min(4,len(df.port.unique()))],
                                  key="forecast_ports")
    model_choice=st.radio("Forecasting method",["VAR","Random Forest","Neural Network (MLP)"],horizontal=True)
    if st.button("Generate forecast",type="primary"):
        panel=make_panel(df,selected_ports)
        if not selected_ports:
            st.error("Select at least one port.")
        elif panel.isna().any().any():
            st.error("Selected ports do not form a complete monthly panel. Resolve missing values before forecasting.")
        elif len(panel)<30:
            st.error("At least 30 continuous monthly observations are required for this prototype.")
        elif panel.shape[1] > max(2,(len(panel)-10)//3) and model_choice=="VAR":
            st.error("The selected VAR is too large for the available history. Select fewer ports.")
        else:
            try:
                if model_choice=="VAR":
                    forecast,_=recursive_var_forecast(panel,horizon)
                elif model_choice=="Random Forest":
                    forecast,_=recursive_rf_forecast(panel,horizon,lags)
                else:
                    forecast,_=recursive_mlp_forecast(panel,horizon,lags)
                out=[]
                for p in selected_ports:
                    o=forecast[f"overseas_cargo_tonnes__{p}"]
                    c=forecast[f"coastal_cargo_tonnes__{p}"]
                    for dt in forecast.index:
                        out.append({"date":dt,"port":p,"overseas_forecast_tonnes":max(0,o.loc[dt]),
                                    "coastal_forecast_tonnes":max(0,c.loc[dt]),
                                    "total_forecast_tonnes":max(0,o.loc[dt])+max(0,c.loc[dt])})
                fc=pd.DataFrame(out)
                st.dataframe(fc,use_container_width=True,hide_index=True)
                fig=px.line(fc,x="date",y="total_forecast_tonnes",color="port",
                            title="Forecast total cargo (tonnes)")
                st.plotly_chart(fig,use_container_width=True)
                st.download_button("Download forecast CSV",fc.to_csv(index=False).encode("utf-8"),
                                   file_name="portcast_forecast.csv",mime="text/csv")
            except Exception as e:
                st.error(f"Forecast failed: {e}")

st.divider()
st.caption("PortCast is a research prototype. Forecasts are decision-support estimates, not operational guarantees. Always show the source report and data status alongside forecasts.")
