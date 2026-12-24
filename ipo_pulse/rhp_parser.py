"""Conservative SEBI RHP / Abridged Prospectus metadata & fundamentals extractor.

Extracts verifiable issue facts and pre-QIB fundamental/valuation metrics ONLY:
  1. Cover page: total issue size, fresh issue, OFS (INR Cr), price band.
  2. Restated Financials & KPIs (Abridged Prospectus Sections 6–7 / RHP Summary):
     Revenue FY24 & FY26, PAT FY24 & FY26, Revenue/PAT CAGR, Basic EPS, RoNW %, NAV.
  3. Basis for Issue/Offer Price (Full RHPs): Industry Peer P/E / listed peers.

Handles direct `.pdf`, `sebi.gov.in/*.html` wrappers, and `.zip` archives (preferring
`RHP*.pdf` over `GID*.pdf`). Caps downloads at 25 MB and never fabricates missing data.
"""

from __future__ import annotations

import io
import math
import re
import statistics
import zipfile
from typing import Any
from urllib.parse import urljoin

import requests
from pypdf import PdfReader

HEADERS = {"User-Agent": "IPO-Pulse/1.0 (+personal-local-dashboard)"}
MAX_DOWNLOAD_BYTES = 25 * 1024 * 1024


def _unit_to_crore(value_str: str, unit_str: str) -> float:
    num = float(value_str.replace(",", "").strip())
    u = unit_str.lower().strip()
    if u.startswith("million") or u == "mn":
        return num / 10.0
    if u.startswith("lakh") or u.startswith("lac"):
        return num / 100.0
    if u.startswith("crore") or u == "cr":
        return num
    return num


def _extract_rupee_amounts_cr(text: str) -> list[float]:
    pat = re.compile(
        r"(?:₹|rs\.?|inr)\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*(million|mn|lakhs?|lacs?|crores?|cr)\b",
        re.IGNORECASE,
    )
    return [round(_unit_to_crore(m.group(1), m.group(2)), 2) for m in pat.finditer(text)]


def _extract_share_counts(text: str) -> list[int]:
    matches = re.findall(r"([0-9][0-9,]{4,})\s+equity\s+shares", text, re.IGNORECASE)
    out: list[int] = []
    for s in matches:
        try:
            val = int(s.replace(",", ""))
            if val >= 100_000:
                out.append(val)
        except ValueError:
            continue
    return out


def _detect_offer_type(scope: str) -> tuple[str | None, str]:
    """Detect ('both' | 'fresh_only' | 'ofs_only') from the SEBI cover table row."""
    cleaned = re.sub(r"\bapplicabl\s+e\b", "applicable", scope, flags=re.IGNORECASE)
    cleaned = re.sub(r"\baggregatin\s+g\b", "aggregating", cleaned, flags=re.IGNORECASE)

    row_match = re.search(
        r"ELIGIBILITY(?:\s+(?:AND|FOR)\s+(?:THE\s+(?:OFFER|ISSUE)|(?:SHARE\s+)?RESERVATIONS?(?:\s+AMONG)?(?:\s+(?:QIBs|NIBs|RIBs|RIIs|NIIs|IIs|IBs|ELIGIBLE|EMPLOYEES|AND|,|\s)+)?))?\s*(.+)",
        cleaned,
        re.IGNORECASE,
    )
    row_head = row_match.group(1).strip() if row_match else cleaned.strip()

    if re.match(r"^(?:[\^*#\s]+)?fresh\s+(?:issue|offer)\s+(?:and|&)\s+offer\s+for\s+sale\b", row_head, re.IGNORECASE):
        return "both", cleaned
    if re.match(r"^(?:[\^*#\s]+)?offer\s+for\s+sale\s+(?:and|&)\s+fresh\s+(?:issue|offer)\b", row_head, re.IGNORECASE):
        return "both", cleaned
    if re.match(r"^(?:[\^*#\s]+)?offer\s+for\s+sale\b", row_head, re.IGNORECASE):
        return "ofs_only", cleaned
    if re.match(r"^(?:[\^*#\s]+)?fresh\s+(?:issue|offer)\b", row_head, re.IGNORECASE):
        return "fresh_only", cleaned

    if re.search(r"offer\s+for\s+sale[^.]{0,120}(?:not\s+applicable|\bnil\b)", cleaned, re.IGNORECASE) and not re.match(
        r"^(?:[\^*#\s]+)?offer\s+for\s+sale\b", row_head, re.IGNORECASE
    ):
        return "fresh_only", cleaned
    return None, cleaned


def parse_cover_page_text(
    text: str,
    fallback_issue_price: float | None = None,
) -> dict[str, Any]:
    """Parse Indian SEBI RHP/Abridged Prospectus cover-page text conservatively."""
    norm = re.sub(r"\s+", " ", text or "")
    warnings: list[str] = []

    price_low: float | None = None
    price_high: float | None = None
    pb_match = re.search(
        r"price\s*band\s*[:\-]?\s*(?:₹|rs\.?)\s*([0-9,]+(?:\.[0-9]+)?)\s*(?:[-–—]|to)\s*(?:₹|rs\.?)\s*([0-9,]+(?:\.[0-9]+)?)",
        norm,
        re.IGNORECASE,
    )
    if pb_match:
        price_low = float(pb_match.group(1).replace(",", ""))
        price_high = float(pb_match.group(2).replace(",", ""))

    cap_price = price_high or fallback_issue_price

    table_match = re.search(
        r"DETAILS OF THE (?:OFFER|ISSUE)(.{0,1400}?)(?:This (?:Offer|Issue) is being made|The (?:Offer|Issue) is being made|GENERAL\s+RISK|RISKS IN RELATION|Page\s+\d+\s+of|$)",
        norm,
        re.IGNORECASE,
    )
    scope = table_match.group(1) if table_match else norm[:2500]
    offer_type, cleaned_scope = _detect_offer_type(scope)

    fresh_cr: float | None = None
    ofs_cr: float | None = None
    total_cr: float | None = None

    amounts = [a for a in _extract_rupee_amounts_cr(cleaned_scope) if 1.0 <= a <= 200_000.0]

    if len(amounts) >= 3:
        a, b, c = amounts[0], amounts[1], amounts[2]
        if abs((a + b) - c) <= max(2.0, c * 0.05):
            fresh_cr, ofs_cr, total_cr = a, b, c
        elif offer_type == "fresh_only" and abs(a - b) <= 1.0:
            fresh_cr, ofs_cr, total_cr = a, 0.0, a
        elif offer_type == "ofs_only" and abs(a - b) <= 1.0:
            fresh_cr, ofs_cr, total_cr = 0.0, a, a
        else:
            warnings.append("Found multiple rupee figures on cover page that did not sum cleanly; verify manually.")
            total_cr = max(a, b, c)
    elif len(amounts) == 2:
        if offer_type == "fresh_only":
            val = amounts[0] if abs(amounts[0] - amounts[1]) <= 1.0 else max(amounts)
            fresh_cr, ofs_cr, total_cr = val, 0.0, val
        elif offer_type == "ofs_only":
            val = amounts[0] if abs(amounts[0] - amounts[1]) <= 1.0 else max(amounts)
            fresh_cr, ofs_cr, total_cr = 0.0, val, val
        elif abs(amounts[0] - amounts[1]) <= 1.0:
            total_cr = amounts[0]
            warnings.append("Duplicate total size found; confirm Fresh vs OFS split.")
        else:
            a, b = amounts[0], amounts[1]
            fresh_cr, ofs_cr, total_cr = a, b, round(a + b, 2)
    elif len(amounts) == 1:
        total_cr = amounts[0]
        if offer_type == "fresh_only":
            fresh_cr, ofs_cr = total_cr, 0.0
        elif offer_type == "ofs_only":
            fresh_cr, ofs_cr = 0.0, total_cr
        else:
            warnings.append("Only total issue size found; Fresh vs OFS split not unambiguous.")

    if total_cr is None and cap_price and cap_price > 0:
        shares = _extract_share_counts(cleaned_scope)
        if len(shares) >= 3 and abs((shares[0] + shares[1]) - shares[2]) <= max(500, shares[2] * 0.02):
            fresh_cr = round((shares[0] * cap_price) / 1e7, 2)
            ofs_cr = round((shares[1] * cap_price) / 1e7, 2)
            total_cr = round((shares[2] * cap_price) / 1e7, 2)
        elif shares:
            total_shares = max(shares)
            est_total = round((total_shares * cap_price) / 1e7, 2)
            if 1.0 <= est_total <= 200_000.0:
                if offer_type == "fresh_only":
                    fresh_cr, ofs_cr, total_cr = est_total, 0.0, est_total
                elif offer_type == "ofs_only":
                    fresh_cr, ofs_cr, total_cr = 0.0, est_total, est_total
                elif len(shares) == 2 and shares[0] != shares[1] and offer_type == "both":
                    f_cr = round((shares[0] * cap_price) / 1e7, 2)
                    o_cr = round((shares[1] * cap_price) / 1e7, 2)
                    fresh_cr, ofs_cr, total_cr = f_cr, o_cr, round(f_cr + o_cr, 2)
                else:
                    total_cr = est_total
                    warnings.append("Computed total size from share count × upper price band; confirm Fresh/OFS split.")

    if total_cr is None:
        warnings.append("Could not confidently parse issue size from cover pages.")

    return {
        "issue_size_cr": total_cr,
        "fresh_issue_cr": fresh_cr,
        "ofs_cr": ofs_cr,
        "price_band_low": price_low,
        "price_band_high": price_high,
        "warnings": warnings,
    }


def _detect_unit_factor(text: str) -> float:
    """Return multiplier converting reported table units into INR Crores (defaults to million=0.1)."""
    low = text.lower()
    if re.search(r"(?:\(?\s*(?:₹|rs\.?|amount|in)?\s*(?:in\s+)?(?:lakhs?|lacs?)\)?)", low):
        return 0.01
    if re.search(r"(?:\(?\s*(?:₹|rs\.?|amount|in)?\s*(?:in\s+)?(?:crores?|cr\.?)\)?)", low):
        return 1.0
    if re.search(r"(?:\(?\s*(?:₹|rs\.?|amount|in)?\s*(?:in\s+)?(?:millions?|mn)\)?)", low):
        return 0.1
    return 0.1


def _extract_row_series(snippet: str) -> list[float]:
    """Extract 3 or 4 numeric column values from a single financial row snippet."""
    # Strip leading parenthetical footnote tags like "(1)" or superscript "(12)" near row label
    cleaned = re.sub(r"⁽[^⁾]+⁾", "", snippet)
    tokens = re.findall(
        r"\(\s*([0-9][0-9,]*\.[0-9]+|[0-9]{1,3}(?:,[0-9]{2,3})+)\s*\)"
        r"|(-?[0-9][0-9,]*\.[0-9]+|-?[0-9]{1,3}(?:,[0-9]{2,3})+)(?:\s*%)?"
        r"|\b(NA|Nil|NIL|-)\b",
        cleaned,
    )
    vals: list[float] = []
    for neg_p, pos, _na in tokens:
        if neg_p:
            vals.append(-float(neg_p.replace(",", "")))
        elif pos:
            vals.append(float(pos.replace(",", "")))
        if len(vals) >= 4:
            break
    return vals


def _pick_fy26_and_fy24(vals: list[float], has_stub: bool) -> tuple[float | None, float | None]:
    if has_stub and len(vals) >= 4:
        return vals[1], vals[3]
    if len(vals) >= 3 and not has_stub:
        return vals[0], vals[2]
    if len(vals) == 4:
        return vals[1], vals[3]
    if len(vals) >= 3:
        return vals[0], vals[2]
    if len(vals) >= 1:
        return vals[0], None
    return None, None


def _compute_cagr_pct(v26: float | None, v24: float | None, years: int = 2) -> float | None:
    if v26 is None or v24 is None or v26 <= 0 or v24 <= 0 or years <= 0:
        return None
    return round(((v26 / v24) ** (1.0 / years) - 1.0) * 100.0, 2)


def parse_fundamentals_text(
    text: str,
    issue_price: float | None = None,
) -> dict[str, Any]:
    """Extract restated financials, EPS, RoNW, NAV, and peer P/E from SEBI RHP/AP text."""
    norm = re.sub(r"\s+", " ", text or "")
    out: dict[str, Any] = {
        "rev_fy24_cr": None,
        "rev_fy26_cr": None,
        "pat_fy24_cr": None,
        "pat_fy26_cr": None,
        "rev_cagr_pct": None,
        "pat_cagr_pct": None,
        "fy26_eps": None,
        "ronw_pct": None,
        "nav_per_share": None,
        "ipo_pe": None,
        "peer_pe": None,
        "valuation_edge": None,
        "research_summary": "",
    }
    if not norm.strip():
        return out

    # Locate actual Section 6 / Summary Restated Financial heading (never prose references)
    fin_anchor = re.search(
        r"(?:Summary\s+of\s+Restated(?:\s+Consolidated|\s+Standalone)?\s+Financial\s+(?:Information|Statements?)"
        r"|Summary\s+of\s+Financial\s+(?:Statements?|Information)"
        r"|Financial\s+KPIs\s+as\s+per\s+Restated)",
        norm,
        re.IGNORECASE,
    )
    if fin_anchor is None:
        fin_anchor = re.search(r"Restated(?:\s+Consolidated|\s+Standalone)?\s+Financial\s+Information", norm, re.IGNORECASE)
    fin_scope = norm[fin_anchor.start() : fin_anchor.start() + 4500] if fin_anchor else norm[:4500]
    unit_factor = _detect_unit_factor(fin_scope[:2200])
    has_stub = bool(
        re.search(
            r"(?:three|six|nine)[-\s]+months?|period\s+ended\s+(?:june|september|december)",
            fin_scope[:1400],
            re.IGNORECASE,
        )
    )

    def _grab_row(pattern: str, scope_text: str = fin_scope) -> list[float]:
        for m in re.finditer(pattern, scope_text, re.IGNORECASE):
            tail = scope_text[m.end() : m.end() + 260]
            # Skip prose references or growth/% rows when grabbing absolute Rupee figures
            if re.match(r"^(?:\s*\([^)]+\))?\s*(?:is|are|was|means|refers|contributed|divided|%)", tail, re.I):
                continue
            vals = _extract_row_series(tail)
            if len(vals) >= 2:
                return vals
        return []

    rev_vals = _grab_row(r"(?:Total\s+)?Revenue\s+from\s+Operations(?!\s*(?:Growth|Margin))(?:\s*(?:\([^)]+\)|⁽[^⁾]+⁾|[#*])){0,3}")
    if rev_vals:
        r26, r24 = _pick_fy26_and_fy24(rev_vals, has_stub)
        if r26 is not None:
            out["rev_fy26_cr"] = round(r26 * unit_factor, 2)
        if r24 is not None:
            out["rev_fy24_cr"] = round(r24 * unit_factor, 2)
        out["rev_cagr_pct"] = _compute_cagr_pct(out["rev_fy26_cr"], out["rev_fy24_cr"])

    pat_vals = _grab_row(
        r"(?:Restated\s+Profit\s+(?:for\s+the\s+period\s*/\s*year|After\s+Tax)|Profit\s+After\s+Tax(?:\s*\(PAT\))?(?!\s*Margin))(?:\s*(?:\([^)]+\)|⁽[^⁾]+⁾|[#*])){0,3}"
    )
    if pat_vals:
        p26, p24 = _pick_fy26_and_fy24(pat_vals, has_stub)
        if p26 is not None:
            out["pat_fy26_cr"] = round(p26 * unit_factor, 2)
        if p24 is not None:
            out["pat_fy24_cr"] = round(p24 * unit_factor, 2)
        out["pat_cagr_pct"] = _compute_cagr_pct(out["pat_fy26_cr"], out["pat_fy24_cr"])

    eps_vals = _grab_row(
        r"(?:Basic\s+Earnings\s*/?\s*\(?loss\)?\s+per\s+Equity\s+Share"
        r"|Earnings\s+Per\s+(?:Equity\s+)?Share\s*[-–—]\s*Basic"
        r"|EPS\s*[-–—]\s*Basic"
        r"|Basic\s+EPS)(?:\s*(?:\([^)]+\)|⁽[^⁾]+⁾|[#*])){0,3}"
    )
    if eps_vals:
        e26, _ = _pick_fy26_and_fy24(eps_vals, has_stub)
        if e26 is not None and abs(e26) < 10_000:
            out["fy26_eps"] = round(e26, 2)

    ronw_vals = _grab_row(
        r"(?:Return\s+on\s+Net\s+Worth|Return\s+on\s+Equity|\bRoNW\b|\bRoE\b)(?:\s*(?:\([^)]+\)|⁽[^⁾]+⁾|[#*])){0,3}"
    )
    if ronw_vals:
        ro26, _ = _pick_fy26_and_fy24(ronw_vals, has_stub)
        if ro26 is not None and -500.0 <= ro26 <= 500.0:
            out["ronw_pct"] = round(ro26, 2)

    nav_vals = _grab_row(r"Net\s+Asset\s+Value\s+(?:Per\s+)?(?:Equity\s+)?Share(?:\s*(?:\([^)]+\)|⁽[^⁾]+⁾|[#*])){0,3}")
    if nav_vals:
        n26, _ = _pick_fy26_and_fy24(nav_vals, has_stub)
        if n26 is not None and abs(n26) < 50_000:
            out["nav_per_share"] = round(n26, 2)

    # Basis for Issue / Offer Price: Industry P/E & peer comparison
    basis_match = re.search(r"BASIS FOR (?:ISSUE|OFFER) PRICE", norm, re.IGNORECASE)
    if basis_match:
        basis_scope = norm[basis_match.start() : basis_match.start() + 14000]
        # Clean OCR word-wrap breaks like "RoN W"
        basis_scope = re.sub(r"\bRoN\s+W\b", "RoNW", basis_scope, flags=re.IGNORECASE)

        if not re.search(r"No\s+listed\s+peers?\s+(?:are|is)\s+available", basis_scope, re.IGNORECASE):
            # Look for individual peer rows under "Listed peers" or "Comparison with Listed"
            peers_sec = re.search(
                r"(?:Listed\s+peers?|Comparison\s+(?:of\s+Accounting\s+Ratios\s+)?with\s+Listed)(.{0,4500})",
                basis_scope,
                re.IGNORECASE,
            )
            peer_pes: list[float] = []
            if peers_sec:
                # Peer row typically has: FaceValue ClosingPrice P/E EPS(B) EPS(D) RoNW% NAV
                row_matches = re.findall(
                    r"(?:Limited|Ltd\.?)\s+(?:Standalone|Consolidated)\s+[0-9,]+\.[0-9]+\s+\d+\s+[0-9,]+\.[0-9]+\s+([0-9,]+\.[0-9]+)\s+-?[0-9,]+\.[0-9]+",
                    peers_sec.group(1),
                    re.IGNORECASE,
                )
                for pm in row_matches:
                    val = float(pm.replace(",", ""))
                    if 1.0 <= val <= 1500.0:
                        peer_pes.append(val)

            if peer_pes:
                # Prefer median to avoid single outlier skewing Peer P/E
                out["peer_pe"] = round(float(statistics.median(peer_pes)), 2)
            else:
                ind_m = re.search(
                    r"Industry\s+(?:Peer\s+Group\s+)?P/E\s+ratio.{0,260}?(?:Average|Composite)\s+([0-9,]+\.[0-9]+)",
                    basis_scope,
                    re.IGNORECASE,
                )
                if ind_m:
                    val = float(ind_m.group(1).replace(",", ""))
                    if 1.0 <= val <= 1500.0:
                        out["peer_pe"] = round(val, 2)

        # Fallback EPS / RoNW / NAV from Basis for Offer Price company row if not found above
        if out["fy26_eps"] is None:
            comp_m = re.search(
                r"(?:Standalone|Consolidated)\s+[0-9,]+\.[0-9]+\s+\d+\s+(?:NA|[\d,.]+)\s+(?:NA|-|[\d,.]+)\s+(-?[0-9,]+\.[0-9]+)\s+-?[0-9,]+\.[0-9]+\s+(-?[0-9,]+\.[0-9]+)\s*%\s+([0-9,]+\.[0-9]+)",
                basis_scope,
                re.IGNORECASE,
            )
            if comp_m:
                out["fy26_eps"] = round(float(comp_m.group(1).replace(",", "")), 2)
                if out["ronw_pct"] is None:
                    out["ronw_pct"] = round(float(comp_m.group(2).replace(",", "")), 2)
                if out["nav_per_share"] is None:
                    out["nav_per_share"] = round(float(comp_m.group(3).replace(",", "")), 2)

        if out["ronw_pct"] is None:
            ro_m = re.search(
                r"Financial Year ended March 31,\s*2026\s+(-?[0-9]+\.[0-9]+)",
                basis_scope,
                re.IGNORECASE,
            )
            if ro_m:
                out["ronw_pct"] = round(float(ro_m.group(1)), 2)

    if issue_price is not None and issue_price > 0 and out["fy26_eps"] is not None and out["fy26_eps"] > 0:
        out["ipo_pe"] = round(float(issue_price) / float(out["fy26_eps"]), 2)

    edge, summary = score_fundamentals(out)
    out["valuation_edge"] = edge
    out["research_summary"] = summary
    return out


def score_fundamentals(metrics: dict[str, Any]) -> tuple[float | None, str]:
    """Compute a transparent, capped [-10, +10] valuation & quality edge score."""
    parts: list[str] = []
    score = 0.0
    used_any = False

    ipo_pe = metrics.get("ipo_pe")
    peer_pe = metrics.get("peer_pe")
    rev_cagr = metrics.get("rev_cagr_pct")
    pat_cagr = metrics.get("pat_cagr_pct")
    ronw = metrics.get("ronw_pct")

    if ipo_pe is not None and ipo_pe > 0:
        used_any = True
        if peer_pe is not None and peer_pe > 0:
            disc_pct = ((peer_pe - ipo_pe) / peer_pe) * 100.0
            pe_pts = max(min((disc_pct / 100.0) * 14.0, 6.0), -6.0)
            score += pe_pts
            parts.append(f"P/E {ipo_pe:.1f}x vs Peers {peer_pe:.1f}x ({disc_pct:+.0f}%)")
        else:
            if ipo_pe <= 18.0:
                score += 2.5
            elif ipo_pe <= 30.0:
                score += 0.5
            elif ipo_pe <= 50.0:
                score -= 1.5
            else:
                score -= 3.5
            parts.append(f"P/E {ipo_pe:.1f}x")
    elif metrics.get("fy26_eps") is not None and metrics["fy26_eps"] <= 0:
        used_any = True
        score -= 4.0
        parts.append(f"Loss-making (EPS {metrics['fy26_eps']:.1f})")

    if rev_cagr is not None:
        used_any = True
        if rev_cagr >= 30.0:
            score += 1.5
        elif rev_cagr >= 15.0:
            score += 0.5
        elif rev_cagr <= -10.0:
            score -= 2.0
        parts.append(f"Rev CAGR {rev_cagr:+.0f}%")

    if pat_cagr is not None:
        used_any = True
        if pat_cagr >= 35.0:
            score += 1.5
        elif pat_cagr <= -20.0:
            score -= 3.0
        parts.append(f"PAT CAGR {pat_cagr:+.0f}%")

    if ronw is not None:
        used_any = True
        if ronw >= 25.0:
            score += 1.5
        elif ronw >= 15.0:
            score += 0.5
        elif ronw < 8.0:
            score -= 1.5
        parts.append(f"RoNW {ronw:.0f}%")

    if not used_any:
        return None, ""

    capped = round(max(min(score, 10.0), -10.0) * 2.0) / 2.0
    return capped, " · ".join(parts)


def _download_bytes_capped(url: str, timeout: int = 25) -> tuple[bytes, str]:
    resp = requests.get(url, headers=HEADERS, timeout=timeout, stream=True)
    resp.raise_for_status()
    chunks = []
    size = 0
    for chunk in resp.iter_content(chunk_size=65536):
        if not chunk:
            continue
        size += len(chunk)
        if size > MAX_DOWNLOAD_BYTES:
            raise ValueError("Prospectus file exceeds 25 MB safety limit.")
        chunks.append(chunk)
    return b"".join(chunks), (resp.headers.get("content-type") or "").lower()


def _pick_zip_pdf(zf: zipfile.ZipFile) -> str:
    """Choose the actual RHP / Prospectus PDF inside a ZIP instead of a GID handbook."""
    infos = [i for i in zf.infolist() if not i.is_dir() and i.filename.lower().endswith(".pdf")]
    if not infos:
        raise ValueError("ZIP archive does not contain a PDF file.")

    def rank(info: zipfile.ZipInfo) -> tuple[int, int]:
        name = info.filename.rsplit("/", 1)[-1].lower()
        is_gid = "gid" in name or "general information" in name
        is_rhp = "rhp" in name or "prospectus" in name or "offer" in name
        score = (2 if is_rhp else 1) - (3 if is_gid else 0)
        return (score, info.file_size)

    best = max(infos, key=rank)
    return best.filename


def _resolve_pdf_bytes(url: str) -> tuple[bytes, str]:
    raw, ctype = _download_bytes_capped(url)
    low_url = url.lower()

    if "html" in ctype or low_url.endswith((".html", ".htm")):
        html_text = raw.decode("utf-8", errors="ignore")
        pdf_links = re.findall(r"""(?:href|src)\s*=\s*["']([^"']+\.pdf[^"']*)["']""", html_text, re.IGNORECASE)
        if not pdf_links:
            pdf_links = re.findall(r"https?://[^\s\"'<>]+\.pdf", html_text, re.IGNORECASE)
        if not pdf_links:
            raise ValueError("No PDF link found inside prospectus HTML page.")
        resolved = urljoin(url, pdf_links[0])
        pdf_bytes, _ = _download_bytes_capped(resolved)
        return pdf_bytes, resolved

    if "zip" in ctype or low_url.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            chosen = _pick_zip_pdf(zf)
            return zf.read(chosen), f"{url}#{chosen}"

    return raw, url


def _collect_fundamental_pages_text(reader: PdfReader) -> str:
    """Collect text of Financial/KPI/Basis pages quickly for both short APs and long RHPs."""
    n = len(reader.pages)
    if n <= 30:
        return "\n".join(reader.pages[i].extract_text() or "" for i in range(n))

    toc_text = "\n".join(reader.pages[i].extract_text() or "" for i in range(min(10, n)))
    toc_norm = re.sub(r"\s+", " ", toc_text)
    target_indices: list[int] = []

    for pat in (
        r"SUMMARY OF FINANCIAL.{0,120}?(\d{2,3})",
        r"BASIS FOR (?:OFFER|ISSUE) PRICE.{0,120}?(\d{2,3})",
    ):
        m = re.search(pat, toc_norm, re.IGNORECASE)
        if m:
            pnum = int(m.group(1))
            start = max(3, pnum - 2)
            end = min(n, pnum + 20)
            target_indices.extend(range(start, end))

    if not target_indices:
        # Sparse scan when TOC page numbers are absent
        target_indices = list(range(30, min(n, 165), 2))

    seen: set[int] = set()
    parts: list[str] = []
    for idx in target_indices:
        if idx in seen:
            continue
        seen.add(idx)
        parts.append(reader.pages[idx].extract_text() or "")
    return "\n".join(parts)


def fetch_and_parse_rhp(
    prospectus_url: str,
    fallback_issue_price: float | None = None,
) -> dict[str, Any]:
    """Download a prospectus URL and extract cover-page metadata + financial/valuation KPIs."""
    if not prospectus_url or not prospectus_url.lower().startswith(("http://", "https://")):
        raise ValueError("Invalid prospectus URL.")
    pdf_bytes, resolved_url = _resolve_pdf_bytes(prospectus_url)
    reader = PdfReader(io.BytesIO(pdf_bytes))
    cover_text = "\n".join(reader.pages[i].extract_text() or "" for i in range(min(3, len(reader.pages))))
    parsed = parse_cover_page_text(cover_text, fallback_issue_price=fallback_issue_price)

    eff_price = parsed.get("price_band_high") or fallback_issue_price
    fund_text = _collect_fundamental_pages_text(reader)
    fundamentals = parse_fundamentals_text(fund_text, issue_price=eff_price)
    parsed.update(fundamentals)
    parsed["resolved_pdf_url"] = resolved_url
    parsed["total_pages"] = len(reader.pages)
    return parsed
