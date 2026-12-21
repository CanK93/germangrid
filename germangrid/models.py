from typing import Literal
from pydantic import BaseModel, ConfigDict

class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")

class Candidate(Strict):
    url: str
    official_page: str
    description: str

class Discovery(Strict):
    documents: list[Candidate]

class Component(Strict):
    kind: str
    value: float
    unit: str
    page: int
    original_value: str
    original_label: str

class Tariff(Strict):
    category: Literal["rlm_annual", "rlm_monthly", "slp", "section14a", "section19", "metering", "reactive_power", "other"]
    area: str
    voltage: Literal["EHS", "EHS_HS", "HS", "HS_MS", "MS", "MS_NS", "NS", "unknown"]
    conditions: str
    hours_min_inclusive: float | None
    hours_max_exclusive: float | None
    scenario: Literal["applicable", "hypothetical", "unknown"]
    net_gross: Literal["net", "gross", "unknown"]
    components: list[Component]

class Extraction(Strict):
    operator_name: str
    year: int
    document_kind: Literal["price_sheet", "peak_windows", "other"]
    publication_status: Literal["final", "preliminary", "unknown"]
    valid_from: str | None
    valid_until: str | None
    tariffs: list[Tariff]
    notes: list[str]
