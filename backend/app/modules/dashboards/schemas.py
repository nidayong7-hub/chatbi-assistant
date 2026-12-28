from datetime import date
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Relative(Strict):
    kind: Literal["relative"] = "relative"
    days: int = Field(default=30, ge=1, le=366)


class Dates(Strict):
    start: date
    end: date

    @model_validator(mode="after")
    def bounds(self) -> Self:
        if (
            not 0 <= (self.end - self.start).days < 366
            or self.start.year < 3
            or self.end.year > 9998
        ):
            raise ValueError("请选择 1 至 366 天")
        return self


class Absolute(Dates):
    kind: Literal["absolute"]


class Options(Strict):
    dimension_ids: list[UUID] = Field(default_factory=list, max_length=1)
    time_dimension_id: UUID | None = None
    top_n: int = Field(default=10, ge=1, le=50)
    comparisons: list[Literal["yoy", "mom"]] = Field(default=["yoy", "mom"], max_length=2)


Chart = Literal["kpi", "line", "bar", "pie", "table"]


class Card(Strict):
    id: UUID | None = None
    dataset_id: UUID
    kind: Literal["metric", "record_count"]
    metric_id: UUID | None = None
    title: str | None = Field(None, max_length=80)
    chart_type: Chart
    width: Literal["half", "full"] = "half"
    position: int = Field(ge=0, le=15)
    options: Options = Field(default_factory=Options)


class Revision(Strict):
    revision: int = Field(ge=0)


class Save(Revision):
    range: Relative | Absolute
    cards: list[Card] = Field(min_length=1, max_length=16)


class Selection(Strict):
    key: UUID
    refs: list[str] = Field(min_length=1, max_length=20)


class Filters(Dates):
    dataset_ids: list[UUID] = Field(default_factory=list, max_length=100)
    grain: Literal["day", "week", "month"] = "day"
    enums: list[Selection] = Field(default_factory=list, max_length=3)


class Run(Strict):
    layout_token: str
    filters: Filters
    force: bool = False
    force_refresh: bool = False


class Choices(Strict):
    layout_token: str
    dataset_ids: list[UUID] = Field(default_factory=list, max_length=100)
    key: UUID
    cursor: int = Field(default=0, ge=0)


class Snapshot(Run):
    result_ref: str


class Drill(Snapshot):
    point_ref: str | None = None


class Insights(Run):
    result_refs: list[str] = Field(max_length=16)
