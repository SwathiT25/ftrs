from fastapi import APIRouter
from pydantic import BaseModel

from socialmon_backend.services.truecaller_service import get_overview, get_pipeline_runs
from socialmon_backend.services.truecaller_number_service import (
    create_number,
    edit_number,
    enable_disable_number,
    get_numbers,
    remove_number,
)

router = APIRouter(
    prefix="/platforms/truecaller",
    tags=["Truecaller"],
)


class NumberRequest(BaseModel):
    number: str
    group: str = "general"


def _result(outcome):
    ok, detail = outcome
    return {"success": ok, "reason": None if ok else detail}


# ============================================================
# OVERVIEW / PIPELINE RUNS
# ============================================================

@router.get("/overview")
def overview():
    return get_overview()


@router.get("/pipeline-runs")
def pipeline_runs():
    return get_pipeline_runs()


# ============================================================
# PHONE NUMBERS
# ============================================================

@router.get("/numbers")
def numbers():
    return get_numbers()


@router.post("/numbers")
def create_number_endpoint(request: NumberRequest):
    return _result(create_number(request.number, request.group))


@router.put("/numbers/{number_id}")
def update_number_endpoint(number_id: int, request: NumberRequest):
    return _result(edit_number(number_id, request.number, request.group))


@router.delete("/numbers/{number_id}")
def delete_number_endpoint(number_id: int):
    return _result(remove_number(number_id))


@router.patch("/numbers/{number_id}/toggle")
def toggle_number_endpoint(number_id: int):
    return _result(enable_disable_number(number_id))
