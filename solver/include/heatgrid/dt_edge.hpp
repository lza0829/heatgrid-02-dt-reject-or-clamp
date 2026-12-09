#pragma once

#include "heatgrid/types.hpp"

#include <string>

namespace heatgrid {

// 越界时间步的对外听边（policy pair 02-dt 的两个互斥面）。
//   Reject    = dt_reject      越界后禁出终场：不写成品表，灯全灭，场次失败
//   StillEmit = dt_still_emit  越界后仍须出终场：稳定微步推进，终场过帽
enum class DtFace { Reject, StillEmit };

struct DtGate {
  DtFace face{DtFace::Reject};
  std::string face_slug{"dt_reject"};  // canonical slug used in markers
  std::string source{"default"};        // cli | env | file | default
  double dt_limit{0.0};                 // FTCS 二维稳定上限（对名义 dt）
  bool over{false};                     // 名义 dt 是否越出稳定区
  int microsteps{1};                    // StillEmit 时把 dt 拆成的稳定微步数
  double micro_dt{0.0};                 // dt / microsteps
};

// 把任意面令牌规范化为两个标准 slug 之一；无法识别返回空串。
// 接受 dt_reject/reject/禁出终场/无终场/0 与 dt_still_emit/still_emit/emit/有终场/1 等。
std::string canonical_face_token(const std::string& raw);

DtFace face_from_slug(const std::string& slug);

// 二维 FTCS（五点差分）稳定界：rx + ry <= 1/2，即
//   dt <= 1 / (2 * alpha * (1/dx^2 + 1/dy^2))
double stability_dt_limit(const GridSpec& spec);

// 最小的 k>=1，使 dt/k <= dt_limit（浮点容差内恰在界上也算合法）。
int stable_microsteps(double dt, double dt_limit);

// 读取持久化听边文件 harness/policies/dt.active 的首个有效行；不存在返回空串。
// 依次查找 HEATGRID_ROOT、当前工作目录、可执行文件相对路径。
std::string read_active_face_file();

// 解析本次推进使用的听边：CLI 第 8 参 > 环境变量 > dt.active 文件 > 默认 dt_reject。
DtGate evaluate_dt_gate(const GridSpec& spec, const std::string& cli_override);

}  // namespace heatgrid
