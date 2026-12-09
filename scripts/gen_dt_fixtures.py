# -*- coding: utf-8 -*-
"""为 02-dt 听边任务落盘越界夹具与邻签槽 reference.csv。

本脚本是“参考场生成器”，推进纪律与 C++ 求解器严格同序：

* 合法场（slot_a_baseline / slot_b_neighbor）：原宏观 FTCS 逐拍推进；
* 越界场（dt_mild_over 略越、dt_hard_over 严重越）：与
  ``solver/src/main_solve.cpp`` 的 dt_still_emit 分支同一套稳定微步纪律——
  k=ceil(dt/dt_limit-1e-12) 个微步，h=dt/k，源项按 ``power*h`` 逐微步注入，
  总物理时长与源总量不变。

因此无论听边切到哪一面：dt_reject 下求解器拒出（不读本参考出表），
dt_still_emit 下求解器微步交出的终场与本参考在 1e-10 量级一致，稳过 0.001 帽。

只写 data/fixtures 下 dt_* 与 slot_* 的 grid_spec/sources/reference；
boundary.txt 与 err_cap.txt 保持既有标准内容不动（邻签边壁表不得被改写）。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from harness.dt_edge import parse_grid_spec, stability_dt_limit, stable_microsteps  # noqa: E402

FIX = ROOT / "data" / "fixtures"

# 两档越界名义步长：都显著越过 dt_limit=1.25，但档位幅度不同、微步数也不同，
# 用以证明听边裁决只认“是否越界 + 所听面”，不随越界幅度翻脸。
DT_TIERS = {
    "dt_mild_over": 1.30,   # 1.04× 界 → k=2，微步 h=0.65（rx=ry=0.13）
    "dt_hard_over": 2.60,   # 2.08× 界 → k=3，微步 h≈0.8667（rx=ry≈0.1733）
}

COMMON_SPEC = {"nx": 16, "ny": 16, "dx": 1.0, "dy": 1.0, "alpha": 0.2, "steps": 20}

# 与 C++ load_sources 相同的 (i, j, power, name)；单热斑落在内部格 (8,9)。
DT_SOURCES = [(8, 9, 0.30, "越界步长热斑")]

SLOT_FIXTURES = ("slot_a_baseline", "slot_b_neighbor")


def step_explicit(cur, nxt, nx, ny, alpha, dx, dy, dt):
    """与 solver/src/stepper.cpp 同构的二维 FTCS 更新（边界格整体拷贝）。"""
    rx = alpha * dt / (dx * dx)
    ry = alpha * dt / (dy * dy)
    for j in range(1, ny - 1):
        for i in range(1, nx - 1):
            c = cur[j][i]
            nxt[j][i] = c + rx * (cur[j][i + 1] - 2.0 * c + cur[j][i - 1]) + ry * (
                cur[j + 1][i] - 2.0 * c + cur[j - 1][i]
            )
    for j in range(ny):
        nxt[j][0] = cur[j][0]
        nxt[j][nx - 1] = cur[j][nx - 1]
    for i in range(nx):
        nxt[0][i] = cur[0][i]
        nxt[ny - 1][i] = cur[ny - 1][i]


def apply_sources(field, sources, dt):
    for i, j, power, _name in sources:
        field[j][i] += power * dt


def apply_boundary(field, nx, ny):
    """与 boundary.cpp 同序：先西/东定温列（全 j），再南/北绝热行（全 i）。"""
    for j in range(ny):
        field[j][0] = 1.0
        field[j][nx - 1] = 0.0
    for i in range(nx):
        field[0][i] = field[1][i]
        field[ny - 1][i] = field[ny - 2][i]


def initial_field(nx, ny):
    cur = [[0.0 for _ in range(nx)] for _ in range(ny)]
    apply_boundary(cur, nx, ny)
    return cur


def run_legal(nx, ny, dx, dy, alpha, dt, steps, sources):
    cur = initial_field(nx, ny)
    nxt = [row[:] for row in cur]
    for _ in range(steps):
        step_explicit(cur, nxt, nx, ny, alpha, dx, dy, dt)
        apply_sources(nxt, sources, dt)
        apply_boundary(nxt, nx, ny)
        cur, nxt = nxt, cur
    return cur


def run_micro(nx, ny, dx, dy, alpha, dt, steps, sources, k):
    """越界宏观步 → k 个稳定微步；物理时长 dt 不变，源按微步切分。"""
    h = dt / k
    cur = initial_field(nx, ny)
    nxt = [row[:] for row in cur]
    for _ in range(steps):
        for _m in range(k):
            step_explicit(cur, nxt, nx, ny, alpha, dx, dy, h)
            apply_sources(nxt, sources, h)
            apply_boundary(nxt, nx, ny)
            cur, nxt = nxt, cur
    return cur, h


def write_csv(path: Path, field) -> None:
    lines = [",".join(f"{v:.10f}" for v in row) for row in field]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def write_grid_spec(path: Path, spec: dict) -> None:
    path.write_text(
        f"nx {spec['nx']}\n"
        f"ny {spec['ny']}\n"
        f"dx {spec['dx']:g}\n"
        f"dy {spec['dy']:g}\n"
        f"alpha {spec['alpha']:g}\n"
        f"dt {spec['dt']:g}\n"
        f"steps {spec['steps']}\n",
        encoding="utf-8", newline="\n",
    )


def write_sources(path: Path, sources) -> None:
    lines = ["# i j power name"]
    for i, j, power, name in sources:
        lines.append(f"{i} {j} {power:g} {name}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def main() -> int:
    # 1) 越界两档：改写格规名义 dt 与热斑表，生成微步参考。
    for name, dt in DT_TIERS.items():
        d = FIX / name
        spec = dict(COMMON_SPEC, dt=dt)
        limit = stability_dt_limit(spec)
        k = stable_microsteps(dt, limit)
        h = dt / k
        rx = COMMON_SPEC["alpha"] * h / COMMON_SPEC["dx"] ** 2
        ry = COMMON_SPEC["alpha"] * h / COMMON_SPEC["dy"] ** 2
        assert rx + ry <= 0.5 + 1e-12, (name, "microstep still unstable", rx + ry)
        write_grid_spec(d / "grid_spec.txt", spec)
        write_sources(d / "sources.txt", DT_SOURCES)
        field, _h = run_micro(
            spec["nx"], spec["ny"], spec["dx"], spec["dy"],
            spec["alpha"], dt, spec["steps"], DT_SOURCES, k,
        )
        write_csv(d / "reference.csv", field)
        print(f"[dt] {name}: dt={dt:g} limit={limit:.6f} k={k} micro_dt={h:.6f} "
              f"rx+ry={rx + ry:.4f} reference.csv rows={len(field)}")

    # 2) 邻签双槽：输入表（grid_spec/boundary/sources）保持出厂字节不动，
    #    只按其既有合法格规与热源补 reference.csv，供双槽脚本对帽。
    for name in SLOT_FIXTURES:
        d = FIX / name
        spec = parse_grid_spec(d / "grid_spec.txt")
        slot_sources = []
        for line in (d / "sources.txt").read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if not parts or parts[0].startswith("#") or len(parts) < 3:
                continue
            slot_sources.append((int(parts[0]), int(parts[1]), float(parts[2]),
                                 parts[3] if len(parts) > 3 else "slot"))
        assert spec["dt"] <= stability_dt_limit(spec) * (1 + 1e-12), name
        field = run_legal(
            int(spec["nx"]), int(spec["ny"]), spec["dx"], spec["dy"],
            spec["alpha"], spec["dt"], int(spec["steps"]), slot_sources,
        )
        write_csv(d / "reference.csv", field)
        print(f"[slot] {name}: legal dt={spec['dt']} steps={int(spec['steps'])} "
              f"sources={len(slot_sources)} reference.csv rows={len(field)}")

    print("gen_dt_fixtures done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
