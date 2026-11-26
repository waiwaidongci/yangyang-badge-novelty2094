from pydantic import BaseModel, ConfigDict, Field

from src.constants.workflow import RunStatus


class RunCreate(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    label: str = Field(min_length=2, max_length=140)
    dataset_id: int = Field(gt=0)
    settings: dict[str, float] = Field(default_factory=dict, max_length=20)


class RunInfo(BaseModel):
    id: int
    label: str
    dataset_id: int
    created_at: str
    status: RunStatus
    settings: dict
    decision: str | None
    version: int = 1
    root_id: int | None = None
    parent_id: int | None = None
    stale: bool = False
    basis_complete: bool = True
    scoped_variants: list[str] | None = None


class RecomputeCreate(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    variants: list[str] | None = Field(default=None, max_length=100)
    all_variants: bool = False
    label: str | None = Field(default=None, min_length=2, max_length=140)
    settings: dict[str, float] | None = Field(default=None, max_length=20)
