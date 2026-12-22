"""Datenmodell: was die KI liefert (Row) und was gespeichert wird (Price)."""
from typing import Literal

from pydantic import BaseModel, ConfigDict

Category = Literal["rlm_annual", "rlm_monthly", "slp", "section14a", "storage", "reserve_capacity",
                   "metering", "reactive_power", "surcharge", "concession", "example", "other"]
Voltage = Literal["EHS", "EHS_HS", "HS", "HS_MS", "MS", "MS_NS", "NS", "none"]
Element = Literal["capacity_price", "energy_price", "base_price", "lump_sum", "other"]
Band = Literal["below_2500", "from_2500", "none"]
Module = Literal["none", "legacy", "module1", "module2", "module3"]
Level = Literal["none", "standard", "high", "low"]
Customer = Literal["none", "general", "heat_pump", "storage_heating", "ev", "street_lighting", "other"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Row(Strict):
    """Genau ein gedruckter Preis. Zahl und Einheit bleiben Originaltext; umgerechnet wird im Code."""
    page: int
    value: str
    unit: str
    label: str
    category: Category
    voltage: Voltage
    element: Element
    band: Band
    module: Module
    net_gross: Literal["net", "gross"]
    # Meist leer, deshalb darf die KI sie weglassen: Das spart rund ein Viertel der Ausgabe.
    tariff_level: Level = "none"
    customer: Customer = "none"
    scenario: Literal["applicable", "hypothetical"] = "applicable"
    area: str = ""
    conditions: str = ""


class DocumentInfo(Strict):
    operator_name: str
    year: int | None
    document_kind: Literal["price_sheet", "peak_windows", "other"]
    publication_status: Literal["final", "preliminary", "unknown"]
    valid_from: str | None


class NotPrice(Strict):
    page: int
    value: str
    reason: str


class ChunkResult(Strict):
    document: DocumentInfo
    prices: list[Row]
    not_prices: list[NotPrice]


class TimeWindow(Strict):
    page: int
    level: Literal["high", "low", "standard"]
    quarters: list[int]
    start: str
    end: str


class WindowResult(Strict):
    windows: list[TimeWindow]


class Price(Row):
    amount: float            # Zahl wie gedruckt
    amount_std: float        # normierter Betrag
    unit_std: str            # EUR/kW/year, EUR/kW/month, ct/kWh, EUR/year, ...
    converted: bool          # True: aus Tagespreisen auf das Jahr hochgerechnet


class Issue(Strict):
    severity: Literal["error", "hint"]
    code: str
    message: str
    page: int | None = None


class Candidate(Strict):
    url: str
    official_page: str


class Discovery(Strict):
    documents: list[Candidate]
