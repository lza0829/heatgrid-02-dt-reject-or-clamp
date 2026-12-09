#include "heatgrid/boundary.hpp"
#include "heatgrid/dt_edge.hpp"
#include "heatgrid/error_metric.hpp"
#include "heatgrid/grid.hpp"
#include "heatgrid/source_term.hpp"
#include "heatgrid/stepper.hpp"

#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>

using namespace heatgrid;

static GridSpec load_spec(const std::string& path) {
  GridSpec s;
  std::ifstream in(path);
  if (!in) throw std::runtime_error("cannot open spec: " + path);
  std::string key;
  while (in >> key) {
    if (key == "nx") in >> s.nx;
    else if (key == "ny") in >> s.ny;
    else if (key == "dx") in >> s.dx;
    else if (key == "dy") in >> s.dy;
    else if (key == "alpha") in >> s.alpha;
    else if (key == "dt") in >> s.dt;
    else if (key == "steps") in >> s.steps;
  }
  return s;
}

int main(int argc, char** argv) {
  try {
    if (argc < 6) {
      std::cerr << "usage: heat_solve <spec> <boundary> <sources> <reference.csv> <out.csv> [err_cap] [dt_face]\n";
      return 2;
    }
    const std::string spec_path = argv[1];
    const std::string bc_path = argv[2];
    const std::string src_path = argv[3];
    const std::string ref_path = argv[4];
    const std::string out_path = argv[5];
    const double err_cap = argc >= 7 ? std::stod(argv[6]) : 1e-3;
    // 第 8 参为可选听边覆盖（dt_reject | dt_still_emit 及别名）；缺省走环境/状态文件。
    const std::string face_override = argc >= 8 ? std::string(argv[7]) : std::string();

    GridSpec spec = load_spec(spec_path);
    BoundarySpec bc = load_boundary(bc_path);
    auto sources = load_sources(src_path);

    const DtGate gate = evaluate_dt_gate(spec, face_override);
    std::cout << "DT_FACE=" << gate.face_slug << "\n";
    std::cout << "DT_FACE_SOURCE=" << gate.source << "\n";
    std::cout << "DT_STABILITY_LIMIT=" << gate.dt_limit << "\n";
    std::cout << "DT_STATUS=" << (gate.over ? "OVER" : "LEGAL") << "\n";

    Field cur = make_uniform(spec, 0.0);
    apply_boundary(cur, bc);
    Field nxt = cur;

    if (gate.over && gate.face == DtFace::Reject) {
      // 禁出终场：删掉该路径上可能残留的旧成品，截面不得出现可当成品的终场表。
      std::remove(out_path.c_str());
      std::cout << "DT_GATE=REJECT\n";
      std::cout << "DT_EMIT_FINAL=0\n";
      std::cout << "OK=0\n";
      std::cout << "ERR_CAP=" << err_cap << "\n";
      std::cout << "SUMMARY=时间步越出稳定区，听边 " << gate.face_slug << " 裁定禁出终场\n";
      std::cout << "LINE=请求 dt=" << spec.dt << " 超过 FTCS 稳定上限 "
                << gate.dt_limit << "，本场按拒出处置\n";
      std::cout << "LINE=未写出终场表；帽内灯与通关并表灯应随场次失败态熄灭\n";
      return 1;
    }

    if (!gate.over) {
      // 时间步一直合法：推进纪律保持原样，逐拍 FTCS，不得改动。
      for (int t = 0; t < spec.steps; ++t) {
        step_explicit(cur, nxt, spec);
        apply_sources(nxt, sources, spec.dt);
        apply_boundary(nxt, bc);
        cur.data.swap(nxt.data);
      }
      std::cout << "DT_GATE=LEGAL\n";
    } else {
      // 仍须出终场：名义步长越界时，把每个宏观步拆成若干稳定微步，物理时长不变。
      GridSpec micro = spec;
      micro.dt = gate.micro_dt;
      for (int t = 0; t < spec.steps; ++t) {
        for (int m = 0; m < gate.microsteps; ++m) {
          step_explicit(cur, nxt, micro);
          apply_sources(nxt, sources, micro.dt);
          apply_boundary(nxt, bc);
          cur.data.swap(nxt.data);
        }
      }
      std::cout << "DT_GATE=MICROSTEP\n";
      std::cout << "LINE=请求 dt=" << spec.dt << " 越出稳定上限 " << gate.dt_limit
                << "，听边 " << gate.face_slug << " 要求仍交终场：拆为 "
                << gate.microsteps << " 个稳定微步 dt=" << gate.micro_dt
                << " 推进，总物理时间不变\n";
    }
    std::cout << "DT_EMIT_FINAL=1\n";

    save_csv_field(cur, out_path);
    Field ref = load_csv_field(ref_path, spec.nx, spec.ny);
    SolveReport rep = compare_to_reference(cur, ref, err_cap);

    std::cout << "OK=" << (rep.ok ? 1 : 0) << "\n";
    std::cout << "MAX_ABS_ERR=" << rep.max_abs_err << "\n";
    std::cout << "ERR_CAP=" << rep.err_cap << "\n";
    std::cout << "SUMMARY=" << rep.summary << "\n";
    for (const auto& line : rep.lines) {
      std::cout << "LINE=" << line << "\n";
    }
    return rep.ok ? 0 : 1;
  } catch (const std::exception& e) {
    std::cerr << "error: " << e.what() << "\n";
    return 3;
  }
}
