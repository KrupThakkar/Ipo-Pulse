"""Pydantic schemas for request/response validation."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field, model_validator


IpoStatus = Literal["coming_soon", "upcoming", "open", "closed", "listed"]
IpoBoard = Literal["mainboard", "sme", "sse"]


class IpoCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    symbol: Optional[str] = Field(default=None, max_length=32)
    slug: Optional[str] = Field(default=None, max_length=120)
    board: IpoBoard = "mainboard"
    sector: str = Field(default="General", max_length=60)
    status: IpoStatus = "open"
    open_date: Optional[str] = Field(default=None, max_length=20)
    close_date: Optional[str] = Field(default=None, max_length=20)
    allotment_date: Optional[str] = Field(default=None, max_length=20)
    listing_date: Optional[str] = Field(default=None, max_length=20)
    price_band_low: Optional[float] = Field(default=None, gt=0)
    price_band_high: Optional[float] = Field(default=None, gt=0)
    issue_price: float = Field(..., gt=0)
    lot_size: Optional[int] = Field(default=None, gt=0)
    issue_size_cr: float = Field(..., gt=0)
    fresh_issue_cr: float = Field(default=0.0, ge=0)
    ofs_cr: float = Field(default=0.0, ge=0)
    qib_sub: float = Field(default=0.0, ge=0)
    nii_sub: float = Field(default=0.0, ge=0)
    rii_sub: float = Field(default=0.0, ge=0)
    total_sub: float = Field(default=0.0, ge=0)
    qib_day1: Optional[float] = Field(default=None, ge=0)
    qib_day2: Optional[float] = Field(default=None, ge=0)
    listing_open_price: Optional[float] = Field(default=None, gt=0)
    listing_gain_pct: Optional[float] = None
    source_url: Optional[str] = Field(default=None, max_length=300)
    prospectus_url: Optional[str] = Field(default=None, max_length=500)
    anchor_quality: Optional[float] = Field(default=None, ge=-10.0, le=10.0)
    anchor_notes: str = Field(default="", max_length=300)
    valuation_edge: Optional[float] = Field(default=None, ge=-20.0, le=20.0)
    research_summary: str = Field(default="", max_length=400)
    notes: str = Field(default="", max_length=500)
    data_source: str = Field(default="Manual Entry", max_length=120)

    @model_validator(mode="after")
    def validate_issue_split(self) -> "IpoCreate":
        if self.fresh_issue_cr == 0.0 and self.ofs_cr == 0.0:
            self.fresh_issue_cr = self.issue_size_cr
        if self.status == "listed" and self.listing_open_price is None and self.listing_gain_pct is None:
            raise ValueError("listing_open_price is required when status is 'listed'.")
        if self.price_band_low is not None and self.price_band_high is not None:
            if self.price_band_low > self.price_band_high:
                raise ValueError("price_band_low cannot exceed price_band_high.")
        return self


class IpoUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=2, max_length=120)
    symbol: Optional[str] = Field(default=None, max_length=32)
    board: Optional[IpoBoard] = None
    sector: Optional[str] = Field(default=None, max_length=60)
    status: Optional[IpoStatus] = None
    open_date: Optional[str] = Field(default=None, max_length=20)
    close_date: Optional[str] = Field(default=None, max_length=20)
    allotment_date: Optional[str] = Field(default=None, max_length=20)
    listing_date: Optional[str] = Field(default=None, max_length=20)
    price_band_low: Optional[float] = Field(default=None, gt=0)
    price_band_high: Optional[float] = Field(default=None, gt=0)
    issue_price: Optional[float] = Field(default=None, gt=0)
    lot_size: Optional[int] = Field(default=None, gt=0)
    issue_size_cr: Optional[float] = Field(default=None, gt=0)
    fresh_issue_cr: Optional[float] = Field(default=None, ge=0)
    ofs_cr: Optional[float] = Field(default=None, ge=0)
    qib_sub: Optional[float] = Field(default=None, ge=0)
    nii_sub: Optional[float] = Field(default=None, ge=0)
    rii_sub: Optional[float] = Field(default=None, ge=0)
    total_sub: Optional[float] = Field(default=None, ge=0)
    qib_day1: Optional[float] = Field(default=None, ge=0)
    qib_day2: Optional[float] = Field(default=None, ge=0)
    listing_open_price: Optional[float] = Field(default=None, gt=0)
    anchor_quality: Optional[float] = Field(default=None, ge=-10.0, le=10.0)
    anchor_notes: Optional[str] = Field(default=None, max_length=300)
    valuation_edge: Optional[float] = Field(default=None, ge=-20.0, le=20.0)
    research_summary: Optional[str] = Field(default=None, max_length=400)
    notes: Optional[str] = Field(default=None, max_length=500)
    data_source: Optional[str] = Field(default=None, max_length=120)


class EstimateRequest(BaseModel):
    issue_price: float = Field(..., gt=0, description="Upper band / cut-off issue price in INR")
    issue_size_cr: Optional[float] = Field(
        default=None, gt=0, description="Total issue size in INR crores (optional; uses 3-feature demand model if omitted)"
    )
    fresh_issue_cr: Optional[float] = Field(default=None, ge=0)
    qib_sub: float = Field(..., ge=0, description="QIB subscription multiple (e.g. 55.4)")
    nii_sub: float = Field(..., ge=0, description="NII/HNI subscription multiple")
    rii_sub: float = Field(..., ge=0, description="Retail (RII) subscription multiple")
    total_sub: Optional[float] = Field(default=None, ge=0, description="Optional overall subscription multiple")
    vix_wait_chg: Optional[float] = Field(default=None, description="India VIX delta between close date and listing morning")
    lot_size: Optional[int] = Field(default=None, gt=0)
    board: IpoBoard = "mainboard"
    # Optional transparent overlay adjustments (not part of baseline regression)
    anchor_quality: float = Field(default=0.0, ge=-10.0, le=10.0)
    valuation_edge: float = Field(default=0.0, ge=-20.0, le=20.0)
    market_regime: float = Field(default=0.0, ge=-15.0, le=15.0)
    qib_surge_ratio: Optional[float] = Field(default=None, ge=0.0)
    use_sample_alpha: float = Field(default=2.0, gt=0.0, le=100.0)
    half_life_days: float = Field(default=180.0, ge=0.0, le=3650.0)
    loss: Literal["huber", "l2"] = "huber"


class AllotmentRequest(BaseModel):
    issue_price: float = Field(..., gt=0)
    lot_size: int = Field(..., gt=0)
    rii_sub: float = Field(..., ge=0)
    snii_sub: float = Field(..., ge=0)
    bnii_sub: float = Field(..., ge=0)
    retail_applications: int = Field(default=1, ge=1, le=50)
    snii_applications: int = Field(default=1, ge=1, le=50)
    bnii_applications: int = Field(default=1, ge=1, le=50)
