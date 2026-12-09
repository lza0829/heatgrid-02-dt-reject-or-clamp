# -*- coding: utf-8 -*-
"""越界时间步听边（policy pair 02-dt：dt_reject | dt_still_emit）。

本模块是“听边”在观测底座里的唯一裁决入口，只用标准库，可被系统 python3
直接以冷进程方式调用（验证持久化与冷启贴边）。

两档语义（同一越界夹具、同一幅度标准，绝不随略越/严重越界翻脸）：

* ``dt_reject``（禁出终场）：名义 dt 超出二维 FTCS 稳定界时，求解器拒出
  成品表（输出路径清空），``OK=0``、退出码 1；截面无终场、帽内灯灭、
  越界并表灯灭、场次失败态成立。
* ``dt_still_emit``（仍须出终场）：求解器把越界宏观步拆成稳定微步推进，
  交出与 reference.csv 对帽的终场（``MAX_ABS_ERR <= err_cap``），
  并表灯只在两场都真实过帽时才亮，不许因“步长曾经非法”而空过。

合法步长场次（基准/cold_west/alt_dual_spot/双槽）在两档下都走原推进纪律，
必须始终绿色；本模块只写 ``data/runs/dt_edge/`` 与 ``harness/policies/dt.active``，
绝不改邻签槽的边壁表与截面。

听边选择优先级：显式参数 > 环境变量（HEATGRID_DT_FACE 等）>
``harness/policies/dt.active`` 持久状态 > 默认 ``dt_reject``。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "data" / "fixtures"
POLICY_DIR = ROOT / "harness" / "policies"
ACTIVE_FILE = POLICY_DIR / "dt.active"
RUNS = ROOT / "data" / "runs" / "dt_edge"
NORMAL_BIN = ROOT / "build" / "normal" / "heat_solve"
ASAN_BIN = ROOT / "build" / "asan" / "heat_solve"
MATRIX_SCRIPT = ROOT / "scripts" / "run_asan_matrix.sh"
DUAL_SCRIPT = ROOT / "scripts" / "run_dual_slot.sh"

FACE_REJECT = "dt_reject"
FACE_EMIT = "dt_still_emit"
FACES = (FACE_REJECT, FACE_EMIT)
DEFAULT_FACE = FACE_REJECT

# 略越界 / 严重越界两档夹具；合法对照在 CONTROL_FIXTURES（"" 表示根基准夹具）。
DT_FIXTURES = ("dt_mild_over", "dt_hard_over")
CONTROL_FIXTURES = ("", "cold_west", "alt_dual_spot", "slot_a_baseline", "slot_b_neighbor")

_ALIASES: dict[str, str] = {
    "dt_reject": FACE_REJECT,
    "reject": FACE_REJECT,
    "no_emit": FACE_REJECT,
    "no-emit": FACE_REJECT,
    "no_final": FACE_REJECT,
    "no-final": FACE_REJECT,
    "ban": FACE_REJECT,
    "closed": FACE_REJECT,
    "禁出终场": FACE_REJECT,
    "无终场": FACE_REJECT,
    "拒出": FACE_REJECT,
    "0": FACE_REJECT,
    "dt_still_emit": FACE_EMIT,
    "still_emit": FACE_EMIT,
    "still-emit": FACE_EMIT,
    "emit": FACE_EMIT,
    "final": FACE_EMIT,
    "open": FACE_EMIT,
    "pass": FACE_EMIT,
    "仍须出终场": FACE_EMIT,
    "有终场": FACE_EMIT,
    "交终场": FACE_EMIT,
    "1": FACE_EMIT,
}

_FACE_ENV_VARS = (
    "HEATGRID_DT_FACE",
    "HEATGRID_DT_POLICY",
    "HEATGRID_POLICY_DT",
    "DT_FACE",
    "DT_POLICY",
)


# --------------------------------------------------------------------------- #
# 听边状态
# --------------------------------------------------------------------------- #

def canonical_face(raw: str | None) -> str | None:
    """把任意面令牌规范成标准 slug；无法识别返回 None。"""
    if raw is None:
        return None
    token = raw.strip()
    if not token:
        return None
    if token in FACES:
        return token
    return _ALIASES.get(token.lower()) if token.lower() in _ALIASES else _ALIASES.get(token)


def read_active_file() -> str:
    try:
        for line in ACTIVE_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                return line
    except OSError:
        pass
    return ""


def get_face() -> str:
    """冷进程每次现读：环境变量优先，其次持久状态文件，最后保守默认拒出。"""
    for name in _FACE_ENV_VARS:
        val = os.environ.get(name)
        if val:
            face = canonical_face(val)
            if face:
                return face
    face = canonical_face(read_active_file())
    return face or DEFAULT_FACE


def set_face(face: str) -> str:
    """切换听边并落盘（原子替换），供冷启后仍贴边。"""
    slug = canonical_face(face)
    if slug is None:
        raise ValueError(f"未知听边面: {face!r}；可选 {', '.join(FACES)} 或其别名")
    POLICY_DIR.mkdir(parents=True, exist_ok=True)
    tmp = ACTIVE_FILE.with_suffix(".active.tmp")
    tmp.write_text(slug + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, ACTIVE_FILE)
    return slug


# --------------------------------------------------------------------------- #
# 格规 / 稳定界 / 输出表
# --------------------------------------------------------------------------- #

def parse_grid_spec(path: Path) -> dict[str, float]:
    spec: dict[str, float] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] in {"nx", "ny", "dx", "dy", "alpha", "dt", "steps"}:
            spec[parts[0]] = float(parts[1])
    return spec


def stability_dt_limit(spec: dict[str, float]) -> float:
    """二维 FTCS 稳定界 dt <= 1 / (2*alpha*(1/dx^2 + 1/dy^2))。"""
    denom = 2.0 * spec["alpha"] * (1.0 / spec["dx"] ** 2 + 1.0 / spec["dy"] ** 2)
    return 1.0 / denom if denom > 0 else 0.0


def stable_microsteps(dt: float, dt_limit: float) -> int:
    """与 solver/src/dt_edge.cpp::stable_microsteps 逐式一致的微步数。"""
    import math
    if not (dt > 0.0) or not (dt_limit > 0.0):
        return 1
    k = math.ceil(dt / dt_limit - 1e-12)
    return max(1, int(k))


def _parse_solver_stdout(text: str) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok_marker": None,
        "max_abs_err": None,
        "err_cap": None,
        "summary": "",
        "dt_face": None,
        "dt_face_source": None,
        "dt_limit": None,
        "dt_status": None,
        "dt_gate": None,
        "dt_emit_final": None,
        "lines": [],
    }
    for ln in text.splitlines():
        if ln.startswith("OK="):
            out["ok_marker"] = ln.split("=", 1)[1].strip() == "1"
        elif ln.startswith("MAX_ABS_ERR="):
            try:
                out["max_abs_err"] = float(ln.split("=", 1)[1].strip())
            except ValueError:
                pass
        elif ln.startswith("ERR_CAP="):
            try:
                out["err_cap"] = float(ln.split("=", 1)[1].strip())
            except ValueError:
                pass
        elif ln.startswith("SUMMARY="):
            out["summary"] = ln.split("=", 1)[1].strip()
        elif ln.startswith("DT_FACE="):
            out["dt_face"] = ln.split("=", 1)[1].strip()
        elif ln.startswith("DT_FACE_SOURCE="):
            out["dt_face_source"] = ln.split("=", 1)[1].strip()
        elif ln.startswith("DT_STABILITY_LIMIT="):
            try:
                out["dt_limit"] = float(ln.split("=", 1)[1].strip())
            except ValueError:
                pass
        elif ln.startswith("DT_STATUS="):
            out["dt_status"] = ln.split("=", 1)[1].strip()
        elif ln.startswith("DT_GATE="):
            out["dt_gate"] = ln.split("=", 1)[1].strip()
        elif ln.startswith("DT_EMIT_FINAL="):
            out["dt_emit_final"] = ln.split("=", 1)[1].strip() == "1"
        elif ln.startswith("LINE="):
            out["lines"].append(ln.split("=", 1)[1].strip())
    return out


def _read_csv_matrix(path: Path) -> list[list[float]]:
    rows: list[list[float]] = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#"):
            continue
        rows.append([float(x) for x in ln.split(",")])
    return rows


def csv_max_abs_diff(out_csv: Path, ref_csv: Path, nx: int, ny: int) -> tuple[float | None, bool]:
    """直接核对成品截面表与 reference 的形状和最大差（不依赖求解器自报）。"""
    try:
        got = _read_csv_matrix(out_csv)
        ref = _read_csv_matrix(ref_csv)
    except (OSError, ValueError):
        return None, False
    if len(got) != ny or len(ref) != ny:
        return None, False
    for row in got:
        if len(row) != nx:
            return None, False
    for row in ref:
        if len(row) != nx:
            return None, False
    m = 0.0
    for j in range(ny):
        for i in range(nx):
            m = max(m, abs(got[j][i] - ref[j][i]))
    return m, True


# --------------------------------------------------------------------------- #
# 单场裁决
# --------------------------------------------------------------------------- #

def fixture_dir(name: str) -> Path:
    return FIX if name == "" else FIX / name


def run_one(
    name: str,
    face: str | None = None,
    bin_path: Path | str | None = None,
    out_dir: Path | str = RUNS,
) -> dict[str, Any]:
    """跑一个夹具并给出五盏互证灯：终场/帽内/并表素材/场次态/听边一致性。"""
    fdir = fixture_dir(name)
    label = name or "base"
    resolved_face = canonical_face(face) or get_face()
    binp = Path(bin_path) if bin_path else NORMAL_BIN

    spec = parse_grid_spec(fdir / "grid_spec.txt")
    limit = stability_dt_limit(spec)
    over = spec["dt"] > limit * (1.0 + 1e-12)
    cap_raw = (fdir / "err_cap.txt").read_text(encoding="utf-8").strip() if (fdir / "err_cap.txt").exists() else "0.001"
    cap = float(cap_raw or "0.001")
    ref_path = fdir / "reference.csv"
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_csv = out_dir / f"{label}.csv"
    if out_csv.exists():
        out_csv.unlink()  # 终场有无必须由本次运行决定，不许吃旧表

    state: dict[str, Any] = {
        "name": label,
        "fixture": str(fdir.relative_to(ROOT)),
        "face": resolved_face,
        "dt": spec.get("dt"),
        "steps": int(spec.get("steps", 0)),
        "dt_limit": limit,
        "over": over,
        "cap": cap,
        "binary": str(binp),
        "returncode": None,
        "ok_marker": None,
        "max_abs_err": None,
        "csv_max_err": None,
        "csv_shape_ok": False,
        "final_present": False,
        "cap_lamp": False,
        "product_cap_ok": False,
        "run_success": False,
        "failure_state": True,
        "gate": None,
        "markers": {},
        "stderr_tail": "",
        "matches_face": False,
        "detail": "",
    }

    if not binp.exists():
        state["detail"] = f"求解器不存在：{binp}（先跑 scripts/build_solver.sh）"
        return state
    if not ref_path.exists():
        state["detail"] = f"缺少 reference.csv：{ref_path}"
        return state

    env = os.environ.copy()
    env["HEATGRID_ROOT"] = str(ROOT)
    env["HEATGRID_DT_FACE"] = resolved_face
    cmd = [
        str(binp),
        str(fdir / "grid_spec.txt"),
        str(fdir / "boundary.txt"),
        str(fdir / "sources.txt"),
        str(ref_path),
        str(out_csv),
        cap_raw,
        resolved_face,  # 第 8 参显式听边，保证调用即裁决
    ]
    try:
        proc = subprocess.run(
            cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=240, env=env
        )
    except subprocess.TimeoutExpired:
        state["detail"] = "求解超时"
        return state

    parsed = _parse_solver_stdout(proc.stdout)
    state["returncode"] = proc.returncode
    state["ok_marker"] = parsed["ok_marker"]
    state["max_abs_err"] = parsed["max_abs_err"]
    state["gate"] = parsed["dt_gate"]
    state["markers"] = {
        k: parsed[k]
        for k in ("dt_face", "dt_face_source", "dt_limit", "dt_status", "dt_gate", "dt_emit_final", "summary")
    }
    if proc.stderr.strip():
        state["stderr_tail"] = "\n".join(proc.stderr.splitlines()[-6:])

    state["final_present"] = out_csv.exists() and out_csv.stat().st_size > 0
    if state["final_present"]:
        csv_err, shape_ok = csv_max_abs_diff(out_csv, ref_path, int(spec["nx"]), int(spec["ny"]))
        state["csv_max_err"] = csv_err
        state["csv_shape_ok"] = shape_ok
        state["product_cap_ok"] = bool(csv_err is not None and csv_err <= cap)

    state["cap_lamp"] = bool(
        parsed["ok_marker"] is True
        and parsed["max_abs_err"] is not None
        and parsed["max_abs_err"] <= cap
    )
    state["run_success"] = bool(
        proc.returncode == 0
        and parsed["ok_marker"] is True
        and state["cap_lamp"]
        and state["final_present"]
        and state["product_cap_ok"]
    )
    state["failure_state"] = bool(proc.returncode != 0 or parsed["ok_marker"] is False)

    # 听边一致性：五盏信号必须与所听面严格同档。
    if not over:
        state["matches_face"] = state["run_success"] and state["gate"] in ("LEGAL", None)
        state["detail"] = "合法步长对照，原推进纪律保持绿色" if state["matches_face"] else "合法步长场次被越界处置误伤"
    elif resolved_face == FACE_REJECT:
        state["matches_face"] = (
            not state["final_present"]
            and state["ok_marker"] is False
            and proc.returncode == 1
            and parsed["dt_gate"] == "REJECT"
            and parsed["dt_emit_final"] is False
            and not state["cap_lamp"]
            and state["failure_state"]
        )
        state["detail"] = (
            "拒出面：无终场表、帽内灯灭、场次失败"
            if state["matches_face"]
            else "拒出面信号打架（终场/灯/退出码/标记不一致）"
        )
    else:
        state["matches_face"] = (
            state["final_present"]
            and state["run_success"]
            and state["cap_lamp"]
            and state["product_cap_ok"]
            and parsed["dt_gate"] == "MICROSTEP"
            and parsed["dt_emit_final"] is True
            and proc.returncode == 0
        )
        state["detail"] = (
            "交出面：微步终场过帽，帽内灯亮、场次成功"
            if state["matches_face"]
            else "交出面未能给出过帽终场或信号不一致"
        )
    return state


def run_matrix(face: str | None = None, bin_path: Path | str | None = None,
               include_controls: bool = True, write_artifacts: bool = True) -> dict[str, Any]:
    """跑略越/严重越两档（+合法对照），汇总听边裁决与真实并表灯。"""
    resolved_face = canonical_face(face) or get_face()
    names = list(DT_FIXTURES) + (list(CONTROL_FIXTURES) if include_controls else [])
    states = [run_one(name, face=resolved_face, bin_path=bin_path) for name in names]
    dt_states = [s for s in states if s["name"] in DT_FIXTURES]
    control_states = [s for s in states if s["name"] in {n or "base" for n in CONTROL_FIXTURES}]

    # 并表灯是真实场次结果的合取：拒出面两场皆失败 → 灯灭；交出面两场真过帽 → 灯亮。
    batch_lamp = all(s["run_success"] for s in dt_states)
    face_consistent = all(s["matches_face"] for s in dt_states) and all(
        s["run_success"] for s in control_states
    )
    dt_limit = dt_states[0]["dt_limit"] if dt_states else stability_dt_limit(parse_grid_spec(FIX / "dt_mild_over" / "grid_spec.txt"))

    verdict: dict[str, Any] = {
        "face": resolved_face,
        "dt_limit": dt_limit,
        "batch_lamp": batch_lamp,
        "face_consistent": face_consistent,
        "dt_states": dt_states,
        "control_states": control_states,
        "states": states,
    }
    if write_artifacts:
        RUNS.mkdir(parents=True, exist_ok=True)
        (RUNS / "dt_batch_summary.json").write_text(
            json.dumps(verdict, ensure_ascii=False, indent=2, default=str) + "\n",
            encoding="utf-8",
        )
        lines = [
            f"DT_EDGE_BATCH face={resolved_face} dt_limit={dt_limit:.6g}",
            f"BATCH_LAMP={'ON' if batch_lamp else 'OFF'} "
            f"FACE_CONSISTENT={'YES' if face_consistent else 'NO'}",
        ]
        for s in states:
            tier = "OVER" if s["over"] else "LEGAL"
            lines.append(
                f"[{s['name']}] dt={s['dt']} {tier} final={'YES' if s['final_present'] else 'NO'} "
                f"cap_lamp={'ON' if s['cap_lamp'] else 'OFF'} "
                f"rc={s['returncode']} ok={s['ok_marker']} "
                f"max_err={s['max_abs_err']} csv_err={s['csv_max_err']} "
                f"gate={s['gate']} match={s['matches_face']}"
            )
        (RUNS / "dt_batch_summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return verdict


# --------------------------------------------------------------------------- #
# 观测页载荷（harness.suite / FastAPI 共用）
# --------------------------------------------------------------------------- #

def _lamp(on: bool) -> str:
    return "亮" if on else "灭"


def dt_edge_view(bin_path: Path | str | None = None) -> dict[str, Any]:
    v = run_matrix(bin_path=bin_path)
    face = v["face"]
    lines = [
        f"当前听边：{face}（持久状态 harness/policies/dt.active，冷启现读）",
        f"二维 FTCS 稳定上限 dt≤{v['dt_limit']:.6g}（按各场 alpha/dx/dy 计算）",
    ]
    rows: list[list[str]] = []
    for s in v["states"]:
        tier = "略越界" if s["name"] == "dt_mild_over" else "严重越界" if s["name"] == "dt_hard_over" else "合法对照"
        lines.append(
            f"{s['name']}（{tier}，dt={s['dt']}）：终场={'有' if s['final_present'] else '无'}，"
            f"帽内灯={_lamp(s['cap_lamp'])}，场次态={'成功' if s['run_success'] else '失败'}，"
            f"裁决={'贴合听边' if s['matches_face'] else '打架'}"
        )
        rows.append([
            s["name"],
            f"{s['dt']:g}",
            tier,
            "有" if s["final_present"] else "无",
            _lamp(s["cap_lamp"]),
            "成功" if s["run_success"] else "失败",
            "过帽" if s["product_cap_ok"] else ("—" if not s["final_present"] else "超帽"),
        ])
    lines.append(
        f"越界并表灯：{'亮（两场终场真实过帽）' if v['batch_lamp'] else '灭（越界场未交合格终场）'}"
    )
    if face == FACE_REJECT:
        summary = "听边 dt_reject：越界两档均无终场，帽内与并表灯灭，场次失败态一致"
        ok = bool(v["face_consistent"])
    else:
        summary = "听边 dt_still_emit：越界两档均交过帽终场，并表灯按真实帽内结果点亮"
        ok = bool(v["face_consistent"] and v["batch_lamp"])
    return {
        "title": "越界步长听边",
        "summary": summary if ok else "听边裁决与各灯信号不一致，整笔错",
        "lines": lines,
        "ok": ok,
        "table": {
            "headers": ["场次", "名义dt", "档位", "终场", "帽内灯", "场次态", "帽内核对"],
            "rows": rows,
        },
        "dt": v,
    }


# --------------------------------------------------------------------------- #
# 整笔核验（题面全部交叉条款 + 换面对调 + 冷启贴边 + 邻签不串 + 访存矩阵）
# --------------------------------------------------------------------------- #

def _sha256(path: Path) -> str:
    import hashlib
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else "<missing>"


def _fresh_matrix_json(face: str | None, env_no_face: bool = False) -> dict[str, Any]:
    """用全新 python 冷进程跑 matrix --json，验证状态文件/环境的冷启语义。"""
    env = os.environ.copy()
    if env_no_face:
        for name in _FACE_ENV_VARS:
            env.pop(name, None)
    cmd = [sys.executable, str(Path(__file__)), "matrix", "--json"]
    if face is not None:
        cmd += ["--face", face]
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=300, env=env)
    if proc.returncode != 0:
        raise RuntimeError(f"冷进程 matrix 失败 rc={proc.returncode}\n{proc.stderr[-2000:]}")
    return json.loads(proc.stdout[proc.stdout.index("{"):])


def _cold_solver_marker(face_env: str | None) -> dict[str, str]:
    """直接起全新求解器进程（不带第 8 参），验证 C++ 自己读听边来源。"""
    out = RUNS / "cold_probe.csv"
    out.unlink(missing_ok=True)
    env = os.environ.copy()
    for name in _FACE_ENV_VARS:
        env.pop(name, None)
    if face_env is not None:
        env["HEATGRID_DT_FACE"] = face_env
    fdir = FIX / "dt_mild_over"
    proc = subprocess.run(
        [str(NORMAL_BIN), str(fdir / "grid_spec.txt"), str(fdir / "boundary.txt"),
         str(fdir / "sources.txt"), str(fdir / "reference.csv"), str(out), "0.001"],
        cwd=str(ROOT), capture_output=True, text=True, timeout=180, env=env,
    )
    markers = _parse_solver_stdout(proc.stdout)
    return {
        "rc": str(proc.returncode),
        "dt_face": str(markers["dt_face"]),
        "source": str(markers["dt_face_source"]),
        "gate": str(markers["dt_gate"]),
        "ok": str(markers["ok_marker"]),
        "out_exists": str(out.exists()),
    }


def verify() -> int:
    checks: list[tuple[str, bool, str]] = []

    def record(clause: str, ok: bool, detail: str = "") -> None:
        checks.append((clause, bool(ok), detail))
        print(f"[{'PASS' if ok else 'FAIL'}] {clause}" + (f" — {detail}" if detail else ""))

    if not NORMAL_BIN.exists():
        print(f"求解器未构建：{NORMAL_BIN}；请先 bash scripts/build_solver.sh")
        return 2
    RUNS.mkdir(parents=True, exist_ok=True)

    slot_b = FIX / "slot_b_neighbor"
    slot_inputs = ["boundary.txt", "grid_spec.txt", "sources.txt"]
    slot_b_hashes_before = {f: _sha256(slot_b / f) for f in slot_inputs}
    slot_a_csv = ROOT / "data" / "runs" / "slot_a.csv"
    slot_b_csv = ROOT / "data" / "runs" / "slot_b.csv"

    # 0) 邻签双槽先跑一圈，留下邻签截面基线。
    dual0 = subprocess.run(["bash", str(DUAL_SCRIPT)], cwd=str(ROOT),
                           capture_output=True, text=True, timeout=300)
    dual_blob0 = dual0.stdout + dual0.stderr
    record("邻签双槽基线跑通且两槽 OK=1",
           dual0.returncode == 0 and "SLOT_A_OK=1" in dual_blob0 and "SLOT_B_OK=1" in dual_blob0,
           f"rc={dual0.returncode}")
    slot_csv_before = {"slot_a": _sha256(slot_a_csv), "slot_b": _sha256(slot_b_csv)}

    # 1) 拒出面（落盘 + 冷进程现读）。
    set_face(FACE_REJECT)
    rej = _fresh_matrix_json(None, env_no_face=True)
    rej_dt = {s["name"]: s for s in rej["dt_states"]}
    record("拒出面持久状态被冷进程读取", rej["face"] == FACE_REJECT, rej["face"])
    for name in DT_FIXTURES:
        s = rej_dt[name]
        record(f"拒出·{name} 越界判定", s["over"] is True, f"dt={s['dt']} limit={s['dt_limit']:.4f}")
        record(f"拒出·{name} 无成品终场表", s["final_present"] is False,
               f"rc={s['returncode']} gate={s['gate']}")
        record(f"拒出·{name} 帽内灯灭", s["cap_lamp"] is False and s["cap_lamp"] is False)
        record(f"拒出·{name} 场次失败态", s["failure_state"] and s["returncode"] == 1 and s["ok_marker"] is False)
        record(f"拒出·{name} 信号与听边一致", s["matches_face"] is True, s["detail"])
    record("拒出面·越界并表灯灭（不空过）", rej["batch_lamp"] is False)
    record("拒出面·合法对照全绿", all(s["run_success"] for s in rej["control_states"]),
           ",".join(f"{s['name']}:{s['run_success']}" for s in rej["control_states"]))
    cold_rej = _cold_solver_marker(None)  # 不设环境 → C++ 读 dt.active=reject
    record("拒出面·C++ 冷进程贴状态文件",
           cold_rej["dt_face"] == FACE_REJECT and cold_rej["gate"] == "REJECT"
           and cold_rej["rc"] == "1" and cold_rej["out_exists"] == "False",
           json.dumps(cold_rej, ensure_ascii=False))

    # 2) 换面到交出面，冷进程重跑两档——终场有无必须整体对调。
    set_face(FACE_EMIT)
    emi = _fresh_matrix_json(None, env_no_face=True)
    emi_dt = {s["name"]: s for s in emi["dt_states"]}
    record("交出面持久状态被冷进程读取", emi["face"] == FACE_EMIT, emi["face"])
    for name in DT_FIXTURES:
        s = emi_dt[name]
        r = rej_dt[name]
        record(f"交出·{name} 交出过帽终场",
               s["final_present"] is True and s["run_success"] is True and s["cap_lamp"] is True
               and s["product_cap_ok"] and s["max_abs_err"] is not None and s["max_abs_err"] <= s["cap"],
               f"max_err={s['max_abs_err']} csv_err={s['csv_max_err']} cap={s['cap']}")
        record(f"换面对调·{name} 终场有无翻转",
               (r["final_present"] is False) and (s["final_present"] is True))
        record(f"换面对调·{name} 帽内灯翻转",
               (r["cap_lamp"] is False) and (s["cap_lamp"] is True))
        record(f"交出·{name} 信号与听边一致", s["matches_face"] is True, s["detail"])
    record("交出面·越界并表灯亮（真实过帽，非空过）", emi["batch_lamp"] is True)
    record("交出面·合法对照仍全绿", all(s["run_success"] for s in emi["control_states"]),
           ",".join(f"{s['name']}:{s['run_success']}" for s in emi["control_states"]))
    cold_emi = _cold_solver_marker(None)  # dt.active 现在是 emit
    record("交出面·C++ 冷进程贴状态文件",
           cold_emi["dt_face"] == FACE_EMIT and cold_emi["gate"] == "MICROSTEP"
           and cold_emi["rc"] == "0" and cold_emi["out_exists"] == "True",
           json.dumps(cold_emi, ensure_ascii=False))

    # 3) 幅度不翻脸：两档在同一面下形态必须同档。
    rej_shape = [(rej_dt[n]["final_present"], rej_dt[n]["cap_lamp"], rej_dt[n]["returncode"]) for n in DT_FIXTURES]
    emi_shape = [(emi_dt[n]["final_present"], emi_dt[n]["cap_lamp"], emi_dt[n]["returncode"]) for n in DT_FIXTURES]
    record("裁决不随越界幅度翻脸（拒出两档同形态）", len(set(rej_shape)) == 1, str(rej_shape))
    record("裁决不随越界幅度翻脸（交出两档同形态）", len(set(emi_shape)) == 1, str(emi_shape))

    # 4) 环境变量换面也生效（无需改文件），且优先级高于文件。
    env_emit = _fresh_matrix_json(FACE_EMIT, env_no_face=True)  # 显式 --face 走参数
    record("CLI 显式面参数生效", env_emit["face"] == FACE_EMIT and env_emit["batch_lamp"] is True)
    cold_env_rej = _cold_solver_marker(FACE_REJECT)  # 文件是 emit，但环境覆盖为 reject
    record("环境变量听边优先于持久文件",
           cold_env_rej["dt_face"] == FACE_REJECT and cold_env_rej["gate"] == "REJECT",
           json.dumps(cold_env_rej, ensure_ascii=False))

    # 5) 邻签槽不串：输入边壁表哈希不变；重跑双槽截面与基线逐字节一致。
    slot_b_hashes_after = {f: _sha256(slot_b / f) for f in slot_inputs}
    record("邻签槽边壁/格规/热斑表未被本场越界处置改写",
           slot_b_hashes_before == slot_b_hashes_after,
           json.dumps(slot_b_hashes_before, ensure_ascii=False))
    dual1 = subprocess.run(["bash", str(DUAL_SCRIPT)], cwd=str(ROOT),
                           capture_output=True, text=True, timeout=300)
    dual_blob1 = dual1.stdout + dual1.stderr
    slot_csv_after = {"slot_a": _sha256(slot_a_csv), "slot_b": _sha256(slot_b_csv)}
    record("邻签双槽重跑仍 OK=1",
           dual1.returncode == 0 and "SLOT_A_OK=1" in dual_blob1 and "SLOT_B_OK=1" in dual_blob1,
           f"rc={dual1.returncode}")
    record("邻签槽截面与越界处置前逐字节一致", slot_csv_before == slot_csv_after,
           json.dumps({"before": slot_csv_before, "after": slot_csv_after}, ensure_ascii=False))

    # 6) 访存矩阵：越界两档必须进矩阵，两面对都跑，ASan 干净。
    matrix = subprocess.run(["bash", str(MATRIX_SCRIPT)], cwd=str(ROOT),
                            capture_output=True, text=True, timeout=600)
    mblob = matrix.stdout + "\n" + matrix.stderr
    mlog = (ROOT / "data" / "runs" / "asan_matrix.log").read_text(encoding="utf-8", errors="replace") if (ROOT / "data" / "runs" / "asan_matrix.log").exists() else ""
    record("访存矩阵脚本返回 0 且标记干净", matrix.returncode == 0 and "ASAN_MATRIX_CLEAN=1" in mblob,
           mblob.strip().splitlines()[-1] if mblob.strip() else "")
    record("越界夹具进入访存矩阵", "=== dt_mild_over" in mlog and "=== dt_hard_over" in mlog)
    record("访存矩阵无 ASan 报错",
           not re.search(r"ERROR: AddressSanitizer|heap-buffer-overflow|use-after-free|LeakSanitizer",
                         mlog + mblob, re.I))
    asan_single = subprocess.run(["bash", str(ROOT / "scripts" / "run_asan.sh")], cwd=str(ROOT),
                                 capture_output=True, text=True, timeout=300)
    ablob = asan_single.stdout + asan_single.stderr
    record("基准场访存巡检 ASAN_CLEAN=1", asan_single.returncode == 0 and "ASAN_CLEAN=1" in ablob,
           ablob.strip().splitlines()[-1] if ablob.strip() else "")

    # 收尾：把听边落回保守默认拒出面（交付态），并留一份最终并表摘要。
    set_face(DEFAULT_FACE)
    final_v = run_matrix(face=DEFAULT_FACE)
    record("最终并表摘要已按交付听边落盘", (RUNS / "dt_batch_summary.json").exists() and final_v["face"] == DEFAULT_FACE)

    failed = [c for c, ok, _ in checks if not ok]
    print("\n" + "=" * 72)
    if failed:
        print(f"VERIFY_DT_EDGE=FAIL ({len(failed)}/{len(checks)} 条未过)")
        for c in failed:
            print(f"  - {c}")
        return 1
    print(f"VERIFY_DT_EDGE=PASS ({len(checks)} 条互证全部一致)")
    return 0


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="热格越界时间步听边裁决（dt_reject / dt_still_emit）")
    sub = ap.add_subparsers(dest="cmd")

    sub.add_parser("status", help="显示当前听边")
    p_set = sub.add_parser("set", help="切换并持久化听边")
    p_set.add_argument("face", help="dt_reject | dt_still_emit（或别名 reject/emit/禁出终场/有终场）")
    p_matrix = sub.add_parser("matrix", help="跑略越/严重越两档与合法对照并落摘要")
    p_matrix.add_argument("--face", default=None)
    p_matrix.add_argument("--json", action="store_true", help="只输出 JSON 裁决")
    p_verify = sub.add_parser("verify", help="按题面整笔核验（换面对调/冷启/邻签/访存）")

    args = ap.parse_args(argv)
    if args.cmd == "status":
        print(get_face())
        return 0
    if args.cmd == "set":
        try:
            slug = set_face(args.face)
        except ValueError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        print(f"DT_FACE_SET={slug} -> {ACTIVE_FILE}")
        return 0
    if args.cmd == "matrix":
        v = run_matrix(face=args.face)
        if args.json:
            print(json.dumps(v, ensure_ascii=False, indent=2, default=str))
        else:
            view = dt_edge_view()
            print(view["title"])
            print(view["summary"])
            for ln in view["lines"]:
                print(f"LINE={ln}")
            print(f"OK={view['ok']}")
        return 0 if (v["face_consistent"] and (v["face"] == FACE_REJECT or v["batch_lamp"])) else 1
    if args.cmd == "verify":
        return verify()
    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
