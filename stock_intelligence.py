"""
Builds one JSON research report per current uptrend candidate.
Data sources: the repository's daily Yahoo Finance price history and yfinance company/financial statement fields.
Management commentary, order books and concall statements are deliberately NOT inferred.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import yfinance as yf

BASE = Path(__file__).resolve().parent
OUTPUT = BASE / "Output"
DATA_DIR = OUTPUT / "data"
REPORT_DIR = DATA_DIR / "intelligence_reports"
DASHBOARD = DATA_DIR / "dashboard.json"
PRICE_DIR = DATA_DIR / "stocks"

def clean(value: Any):
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if hasattr(value, "item"):
        try:
            value = value.item()
        except Exception:
            pass
    if isinstance(value, (int, float)):
        value = float(value)
        return round(value, 4) if math.isfinite(value) else None
    return value

def first_value(info: dict, *keys):
    for key in keys:
        value = clean(info.get(key))
        if value is not None:
            return value
    return None

def find_row(frame: pd.DataFrame, *names):
    if frame is None or frame.empty:
        return None
    lookup = {str(idx).strip().lower(): idx for idx in frame.index}
    for name in names:
        key = name.strip().lower()
        if key in lookup:
            return frame.loc[lookup[key]]
    for idx in frame.index:
        label = str(idx).strip().lower()
        if any(name.strip().lower() in label for name in names):
            return frame.loc[idx]
    return None

def statement_series(frame: pd.DataFrame, *names):
    row = find_row(frame, *names)
    if row is None:
        return []
    pairs = []
    for date, value in row.items():
        val = clean(value)
        if val is not None:
            try:
                stamp = pd.Timestamp(date)
                pairs.append((stamp, val))
            except Exception:
                continue
    pairs.sort(key=lambda item: item[0])
    return [{"period": d.strftime("%Y-%m"), "value": v} for d, v in pairs[-8:]]

def latest_yoy(series):
    if len(series) < 5:
        return None
    old = series[-5]["value"]
    new = series[-1]["value"]
    if old in (None, 0):
        return None
    return round((new / abs(old) - 1) * 100, 2)

def local_price_history(ticker: str):
    path = PRICE_DIR / (re.sub(r"[^A-Za-z0-9._-]", "_", ticker) + ".csv")
    if not path.exists():
        return pd.DataFrame()
    try:
        frame = pd.read_csv(path)
        if not {"Date", "Close"}.issubset(frame.columns):
            return pd.DataFrame()
        frame["Date"] = pd.to_datetime(frame["Date"], errors="coerce")
        frame["Close"] = pd.to_numeric(frame["Close"], errors="coerce")
        return frame.dropna(subset=["Date", "Close"]).sort_values("Date")
    except Exception:
        return pd.DataFrame()

def technical_snapshot(stock: dict, prices: pd.DataFrame):
    close = prices["Close"] if not prices.empty else pd.Series(dtype=float)
    result = {}
    for key in ["Trend", "RSI 14", "20 EMA", "50 EMA", "200 EMA",
                "1M %", "3M %", "6M %", "1Y %", "From 52W High %",
                "20EMA Slope %"]:
        result[key] = clean(stock.get(key))
    if len(close):
        result["Latest local close date"] = prices["Date"].iloc[-1].strftime("%Y-%m-%d")
    return result

def build_report(stock: dict, data_as_of: str):
    symbol = str(stock.get("Symbol") or "").strip().upper()
    ticker = str(stock.get("YahooTicker") or (symbol + ".NS")).strip()
    prices = local_price_history(ticker)
    history = pd.Series(dtype=float) if prices.empty else prices["Close"].astype(float)
    price = clean(history.iloc[-1]) if len(history) else clean(stock.get("Price"))

    info = {}
    quarterly_income = pd.DataFrame()
    quarterly_cash = pd.DataFrame()
    quarterly_balance = pd.DataFrame()
    provider_notes = []
    try:
        obj = yf.Ticker(ticker)
        try:
            info = obj.get_info() or {}
        except Exception as exc:
            provider_notes.append("Company profile/valuation fields unavailable from Yahoo Finance: " + str(exc)[:180])
        for attr, label in [
            ("quarterly_income_stmt", "quarterly income statement"),
            ("quarterly_cashflow", "quarterly cash flow"),
            ("quarterly_balance_sheet", "quarterly balance sheet"),
        ]:
            try:
                value = getattr(obj, attr)
                if isinstance(value, pd.DataFrame):
                    if attr == "quarterly_income_stmt": quarterly_income = value
                    elif attr == "quarterly_cashflow": quarterly_cash = value
                    else: quarterly_balance = value
            except Exception as exc:
                provider_notes.append(label.capitalize() + " unavailable: " + str(exc)[:160])
    except Exception as exc:
        provider_notes.append("Yahoo Finance company lookup failed: " + str(exc)[:180])

    revenue = statement_series(quarterly_income, "Total Revenue", "Operating Revenue", "Revenue")
    operating = statement_series(quarterly_income, "Operating Income", "Operating Profit")
    net_income = statement_series(quarterly_income, "Net Income", "Net Income Common Stockholders")
    eps = statement_series(quarterly_income, "Diluted EPS", "Basic EPS")
    op_cash = statement_series(quarterly_cash, "Operating Cash Flow", "Cash Flow From Continuing Operating Activities")
    capex = statement_series(quarterly_cash, "Capital Expenditure", "Capital Expenditures")
    debt = statement_series(quarterly_balance, "Total Debt", "Long Term Debt And Capital Lease Obligation")
    cash = statement_series(quarterly_balance, "Cash And Cash Equivalents", "Cash Cash Equivalents And Short Term Investments")
    fcf = []
    capex_by_period = {x["period"]: x["value"] for x in capex}
    for item in op_cash:
        if item["period"] in capex_by_period:
            fcf.append({"period": item["period"], "value": item["value"] - abs(capex_by_period[item["period"]])})

    quarterly = {
        "Revenue": revenue, "Operating income": operating, "Net income": net_income,
        "Diluted EPS": eps, "Operating cash flow": op_cash,
        "Capital expenditure": capex, "Free cash flow (calculated)": fcf,
        "Total debt": debt, "Cash and equivalents": cash,
    }
    rev_yoy = latest_yoy(revenue)
    profit_yoy = latest_yoy(net_income)
    technical = technical_snapshot(stock, prices)

    valuation = {
        "Market cap": first_value(info, "marketCap"),
        "Trailing P/E": first_value(info, "trailingPE"),
        "Forward P/E": first_value(info, "forwardPE"),
        "Price / book": first_value(info, "priceToBook"),
        "Return on equity (%)": (first_value(info, "returnOnEquity") * 100
                                  if first_value(info, "returnOnEquity") is not None else None),
        "Profit margin (%)": (first_value(info, "profitMargins") * 100
                              if first_value(info, "profitMargins") is not None else None),
        "Operating margin (%)": (first_value(info, "operatingMargins") * 100
                                 if first_value(info, "operatingMargins") is not None else None),
        "Debt / equity": first_value(info, "debtToEquity"),
        "Dividend yield (%)": (first_value(info, "dividendYield") * 100
                               if first_value(info, "dividendYield") is not None else None),
    }

    findings, risks, notes = [], [], []
    trend = technical.get("Trend")
    if trend == "Uptrend":
        findings.append("The dashboard's rules-based trend model currently classifies this stock as Uptrend.")
    else:
        risks.append("The dashboard's current trend label is not Uptrend; the report may be stale if the dashboard changed during generation.")
    rsi = technical.get("RSI 14")
    if rsi is not None:
        if rsi >= 70: risks.append(f"RSI(14) is {rsi:.1f}, indicating an extended/overbought momentum reading.")
        elif rsi >= 50: findings.append(f"RSI(14) is {rsi:.1f}, above the neutral 50 level.")
        else: risks.append(f"RSI(14) is {rsi:.1f}, below the neutral 50 level.")
    for key, label in [("1M %", "1-month"), ("3M %", "3-month"), ("6M %", "6-month"), ("1Y %", "1-year")]:
        val = technical.get(key)
        if val is not None:
            (findings if val >= 0 else risks).append(f"{label} price return is {val:+.2f}% based on the dashboard data.")
    if rev_yoy is not None:
        (findings if rev_yoy >= 0 else risks).append(f"Latest available quarterly revenue is {rev_yoy:+.1f}% year-on-year.")
    else:
        notes.append("Revenue YoY could not be calculated because fewer than five quarterly observations were available.")
    if profit_yoy is not None:
        (findings if profit_yoy >= 0 else risks).append(f"Latest available quarterly net income is {profit_yoy:+.1f}% year-on-year.")
    else:
        notes.append("Net-income YoY could not be calculated because fewer than five quarterly observations were available.")
    if not op_cash:
        notes.append("Quarterly operating cash-flow data was not returned by Yahoo Finance.")
    if not valuation["Trailing P/E"] and not valuation["Forward P/E"]:
        notes.append("P/E valuation fields were unavailable from the provider.")
    if provider_notes:
        notes.extend(provider_notes)
    if not findings:
        findings.append("The available data is insufficient for a positive evidence-based observation.")
    if not risks:
        risks.append("No additional automated risk flag was triggered; this does not mean the stock is risk-free.")

    company_name = first_value(info, "longName", "shortName") or symbol
    sector = first_value(info, "sector", "industry") or stock.get("Sector")
    generated = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    safe_symbol = re.sub(r"[^A-Z0-9._-]", "", symbol)
    return {
        "symbol": symbol, "companyName": company_name, "sector": sector,
        "generatedAt": generated, "dataAsOf": data_as_of, "yahooTicker": ticker,
        "price": price, "technical": technical, "valuation": valuation,
        "quarterly": quarterly, "revenueYoYGrowthPct": rev_yoy,
        "netIncomeYoYGrowthPct": profit_yoy, "findings": findings[:8],
        "risks": risks[:8],
        "dataNotes": [
            "Price, EMA, RSI and return fields are taken from this repository's daily dashboard dataset.",
            "Company profile, valuation and quarterly statements are retrieved from Yahoo Finance when available.",
            "Free cash flow is calculated as operating cash flow minus the absolute value of capital expenditure.",
            "Management guidance, concall commentary and order-book claims are not generated or attributed without reviewing dated primary-source documents.",
            "This is an automated screening report, not a buy/sell recommendation.",
            *notes,
        ],
        "concallAndDisclosureSources": [
            {"label": f"{symbol} company announcements on NSE", "url": "https://www.nseindia.com/companies-listing/corporate-filings-announcements"},
            {"label": f"{symbol} concall transcripts and summaries search", "url": f"https://www.google.com/search?q={symbol}+concall+transcript+investor+presentation"},
            {"label": f"{symbol} financials on Screener", "url": f"https://www.screener.in/company/{symbol}/"},
        ],
    }


def build_focus_rankings(stocks: list[dict], data_as_of: str):
    """Build a transparent technical + available-fundamentals focus ranking."""
    candidates = [s for s in stocks if s.get("Trend") == "Uptrend"]
    ordered = sorted(candidates, key=lambda s: float(s.get("Strength Score") or 0), reverse=True)
    strength_rank = {str(s.get("Symbol")): i for i, s in enumerate(ordered)}
    results = []

    def number(value):
        try:
            value = float(value)
            return value if math.isfinite(value) else None
        except (TypeError, ValueError):
            return None

    for stock in candidates:
        symbol = str(stock.get("Symbol") or "").upper()
        report_path = REPORT_DIR / (re.sub(r"[^A-Z0-9._-]", "", symbol) + ".json")
        report = {}
        if report_path.exists():
            try:
                candidate_report = json.loads(report_path.read_text(encoding="utf-8"))
                if candidate_report.get("dataAsOf") == data_as_of:
                    report = candidate_report
            except Exception:
                pass

        strength = number(stock.get("Strength Score"))
        rank_index = strength_rank.get(symbol, len(ordered))
        strength_points = 20.0 if len(ordered) <= 1 else 20.0 * (1 - rank_index / (len(ordered) - 1))
        price, ema20 = number(stock.get("Price")), number(stock.get("20 EMA"))
        ema50, ema200 = number(stock.get("50 EMA")), number(stock.get("200 EMA"))
        slope, rsi = number(stock.get("20EMA Slope %")), number(stock.get("RSI 14"))

        ema_points = 0.0
        if all(v is not None for v in (price, ema20, ema50, ema200)):
            if price > ema20 > ema50 > ema200: ema_points = 15.0
            elif price > ema50 > ema200: ema_points = 11.0
            elif price > ema200: ema_points = 6.0
        slope_points = 5.0 if slope is not None and slope > 0 else 0.0
        if rsi is None: rsi_points = 0.0
        elif 55 <= rsi <= 70: rsi_points = 10.0
        elif 50 <= rsi < 55: rsi_points = 8.0
        elif 70 < rsi <= 80: rsi_points = 7.0
        elif rsi > 80: rsi_points = 3.0
        elif 40 <= rsi < 50: rsi_points = 4.0
        else: rsi_points = 0.0

        return_points = 0.0
        positive_returns = []
        for key, weight in {"1M %": 3.0, "3M %": 4.0, "6M %": 4.0, "1Y %": 4.0}.items():
            value = number(stock.get(key))
            if value is not None and value > 0:
                return_points += weight
                positive_returns.append(key.replace(" %", ""))
        technical_score = round(strength_points + ema_points + slope_points + rsi_points + return_points, 2)

        valuation = report.get("valuation") or {}
        revenue_yoy = number(report.get("revenueYoYGrowthPct"))
        profit_yoy = number(report.get("netIncomeYoYGrowthPct"))
        roe = number(valuation.get("Return on equity (%)"))
        margin = number(valuation.get("Profit margin (%)"))
        debt_equity = number(valuation.get("Debt / equity"))
        fundamental_earned = fundamental_available = 0.0
        fundamental_reasons = []

        if roe is not None:
            fundamental_available += 10
            points = 10 if roe >= 20 else 7 if roe >= 15 else 4 if roe >= 10 else 0
            fundamental_earned += points
            if points: fundamental_reasons.append(f"ROE {roe:.1f}%")
        if revenue_yoy is not None:
            fundamental_available += 8
            points = 8 if revenue_yoy >= 20 else 6 if revenue_yoy > 0 else 0
            fundamental_earned += points
            if points: fundamental_reasons.append(f"Revenue YoY {revenue_yoy:+.1f}%")
        if profit_yoy is not None:
            fundamental_available += 8
            points = 8 if profit_yoy >= 20 else 6 if profit_yoy > 0 else 0
            fundamental_earned += points
            if points: fundamental_reasons.append(f"Net income YoY {profit_yoy:+.1f}%")
        if margin is not None:
            fundamental_available += 4
            points = 4 if margin >= 10 else 2 if margin > 0 else 0
            fundamental_earned += points
            if points: fundamental_reasons.append(f"Profit margin {margin:.1f}%")
        if debt_equity is not None:
            fundamental_available += 5
            points = 5 if debt_equity <= 50 else 3 if debt_equity <= 100 else 0
            fundamental_earned += points
            if points: fundamental_reasons.append(f"Debt/equity {debt_equity:.1f}")

        coverage = round(fundamental_available / 35 * 100, 1)
        if fundamental_available and coverage >= 50:
            quality_score = round(technical_score + fundamental_earned / fundamental_available * 35, 2)
            score_type = "Technical + fundamentals"
        else:
            quality_score = round(technical_score, 2)
            score_type = "Technical only · limited fundamentals"

        risks = []
        if rsi is not None and rsi > 80: risks.append("RSI overbought")
        elif rsi is not None and rsi > 70: risks.append("RSI elevated")
        if price is not None and ema20 and ema20 > 0 and price / ema20 - 1 > 0.20: risks.append("Price >20% above 20 EMA")
        if price is not None and ema20 is not None and price < ema20: risks.append("Below 20 EMA")
        pe = number(valuation.get("Trailing P/E"))
        if pe is not None and pe > 60: risks.append(f"High P/E ({pe:.1f})")
        if revenue_yoy is not None and revenue_yoy < 0: risks.append("Revenue declining YoY")
        if profit_yoy is not None and profit_yoy < 0: risks.append("Net income declining YoY")
        if debt_equity is not None and debt_equity > 100: risks.append("High debt/equity")
        if coverage < 50: risks.append("Limited fundamental data")

        reasons = []
        if strength is not None: reasons.append(f"Strength score {strength:.2f} (rank #{rank_index + 1} of {len(ordered)}).")
        if ema_points >= 11: reasons.append("Price and key EMAs show a positive alignment.")
        elif ema_points > 0: reasons.append("Price is above the 200 EMA.")
        if slope_points: reasons.append(f"20 EMA slope is positive ({slope:.2f}%).")
        if rsi is not None: reasons.append(f"RSI(14) is {rsi:.1f}.")
        if positive_returns: reasons.append("Positive returns: " + ", ".join(positive_returns) + ".")
        reasons.extend(fundamental_reasons[:3])
        if not reasons: reasons.append("Insufficient data for strong positive observations.")

        results.append({
            "symbol": symbol, "sector": stock.get("Sector"), "price": price,
            "strength": strength, "strengthRank": rank_index + 1,
            "qualityScore": quality_score, "technicalScore": technical_score,
            "fundamentalCoveragePct": coverage, "scoreType": score_type,
            "dataAsOf": data_as_of, "rsi": rsi, "trailingPE": pe,
            "revenueYoYGrowthPct": revenue_yoy, "netIncomeYoYGrowthPct": profit_yoy,
            "roePct": roe, "debtEquity": debt_equity,
            "reasons": reasons[:6], "risks": risks,
        })

    results.sort(key=lambda x: (x["qualityScore"], x["fundamentalCoveragePct"], x["strength"] or 0), reverse=True)
    for index, item in enumerate(results, 1): item["focusRank"] = index
    return {
        "dataAsOf": data_as_of,
        "generatedAt": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "methodology": {
            "technicalMax": 65,
            "technicalWeights": {"strength percentile": 20, "EMA alignment": 15, "positive 20 EMA slope": 5, "RSI momentum": 10, "positive 1M/3M/6M/1Y returns": 15},
            "fundamentalMax": 35,
            "fundamentalWeights": {"ROE": 10, "revenue YoY": 8, "net income YoY": 8, "profit margin": 4, "debt/equity": 5},
            "missingData": "Fundamental points are normalized only when at least 50% of fundamental weight is available; otherwise the displayed score is technical-only and capped at 65.",
            "disclaimer": "Research prioritization only; not a buy/sell signal. Valuation, event risk, liquidity and original company disclosures still require review."
        },
        "candidateCount": len(results), "stocks": results,
    }

def main():
    parser = argparse.ArgumentParser(description="Generate Stock Intelligence JSON reports.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--all-uptrends", action="store_true", help="Generate reports for all current uptrend candidates.")
    group.add_argument("--ticker", help="Generate one report using an NSE symbol, e.g. RELIANCE.")
    parser.add_argument("--delay", type=float, default=0.35, help="Seconds between company lookups in batch mode.")
    args = parser.parse_args()
    if not DASHBOARD.exists():
        raise SystemExit(f"Dashboard data not found: {DASHBOARD}. Run fetch_data.py first.")
    dashboard = json.loads(DASHBOARD.read_text(encoding="utf-8"))
    stocks = dashboard.get("stocks", [])
    as_of = dashboard.get("asOf", "unknown")
    if args.all_uptrends:
        selected = [s for s in stocks if s.get("Trend") == "Uptrend"]
    else:
        wanted = args.ticker.strip().upper().removesuffix(".NS")
        selected = [s for s in stocks if str(s.get("Symbol", "")).upper() == wanted]
        if not selected:
            selected = [{"Symbol": wanted, "YahooTicker": wanted + ".NS", "Sector": "Unknown"}]
    if not selected:
        print("No current uptrend candidates found; no reports generated.")
        return 0
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    ok = 0
    failed = 0
    for index, stock in enumerate(selected, 1):
        symbol = str(stock.get("Symbol") or "").upper()
        try:
            report = build_report(stock, as_of)
            path = REPORT_DIR / (re.sub(r"[^A-Z0-9._-]", "", symbol) + ".json")
            path.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
            ok += 1
            print(f"[{index}/{len(selected)}] Saved {path.relative_to(BASE)}")
        except Exception as exc:
            failed += 1
            print(f"[{index}/{len(selected)}] FAILED {symbol}: {exc}")
        if index < len(selected) and args.all_uptrends:
            time.sleep(max(0, args.delay))
    print(f"Completed: {ok} reports saved, {failed} failed, {len(selected)} candidates.")
    if args.all_uptrends:
        focus = build_focus_rankings(stocks, as_of)
        focus_path = DATA_DIR / "focus_stocks.json"
        focus_path.write_text(json.dumps(focus, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        print(f"Saved {focus_path.relative_to(BASE)} with {focus['candidateCount']} ranked candidates.")
    return 0 if ok else 1

if __name__ == "__main__":
    raise SystemExit(main())
