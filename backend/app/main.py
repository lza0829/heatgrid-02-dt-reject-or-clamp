"""
热格控制面：只回 title/summary/lines/table/report/ok，禁止把原始结构包甩给页面。
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from harness import dt_edge, suite

app = FastAPI(title="热格", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class DtFaceBody(BaseModel):
    face: str


def ui_only(payload: dict) -> dict:
    out: dict[str, Any] = {
        "title": payload.get("title") or "",
        "summary": payload.get("summary") or "",
        "lines": list(payload.get("lines") or []),
    }
    if payload.get("table") is not None:
        out["table"] = payload["table"]
    if payload.get("report"):
        out["report"] = payload["report"]
    if "ok" in payload:
        out["ok"] = bool(payload["ok"])
    return out


@app.get("/api/health")
def health():
    return ui_only(
        {
            "title": "健康",
            "summary": "热格控制面可用",
            "lines": ["二维热传导格网观测就绪"],
            "ok": True,
        }
    )


@app.get("/api/grid")
def api_grid():
    return ui_only(suite.catalog_view())


@app.post("/api/profile")
def api_profile():
    return ui_only(suite.run_solve())


@app.get("/api/error")
def api_error():
    return ui_only(suite.error_view())


@app.get("/api/boundary")
def api_boundary():
    return ui_only(suite.boundary_view())


@app.get("/api/sources")
def api_sources():
    return ui_only(suite.sources_view())


@app.post("/api/memory")
def api_memory():
    return ui_only(suite.asan_view())


@app.post("/api/suite")
def api_suite():
    return ui_only(suite.suite_view())


@app.post("/api/dual")
def api_dual():
    return ui_only(suite.dual_slot_view())


@app.get("/api/dt-face")
def api_dt_face_get():
    """读取当前持久听边（冷进程现读 harness/policies/dt.active）。"""
    return {"face": dt_edge.get_face(), "faces": list(dt_edge.FACES),
            "active_file": str(dt_edge.ACTIVE_FILE)}


@app.post("/api/dt-face")
def api_dt_face_set(body: DtFaceBody):
    """切换听边并原子落盘；未知面令牌返回 400，不做静默切换。"""
    try:
        slug = dt_edge.set_face(body.face)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "face": slug, "active_file": str(dt_edge.ACTIVE_FILE)}


@app.post("/api/dt-edge")
def api_dt_edge():
    """越界听边裁决页：两档越界 + 合法对照的五灯互证载荷（UI 白名单投影）。"""
    return ui_only(suite.dt_edge_view())


@app.post("/api/batch")
def api_batch():
    return ui_only(suite.batch_fields_view())


@app.get("/api/guide")
def api_guide():
    return ui_only(suite.guide_view())
