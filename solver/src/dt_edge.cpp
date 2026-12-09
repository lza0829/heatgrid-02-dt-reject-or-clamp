#include "heatgrid/dt_edge.hpp"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <cstdlib>
#include <fstream>
#include <sstream>
#include <unistd.h>  // readlink

namespace heatgrid {

namespace {

std::string trim_copy(const std::string& s) {
  size_t a = 0;
  while (a < s.size() && std::isspace(static_cast<unsigned char>(s[a]))) ++a;
  size_t b = s.size();
  while (b > a && std::isspace(static_cast<unsigned char>(s[b - 1]))) --b;
  return s.substr(a, b - a);
}

bool iequals(const std::string& a, const std::string& b) {
  if (a.size() != b.size()) return false;
  for (size_t i = 0; i < a.size(); ++i) {
    if (std::tolower(static_cast<unsigned char>(a[i])) !=
        std::tolower(static_cast<unsigned char>(b[i]))) {
      return false;
    }
  }
  return true;
}

std::string first_nonempty_line(const std::string& path) {
  std::ifstream in(path);
  if (!in) return "";
  std::string line;
  while (std::getline(in, line)) {
    std::string t = trim_copy(line);
    if (t.empty() || t[0] == '#') continue;
    return t;
  }
  return "";
}

std::string exe_dir() {
  char buf[4096];
  ssize_t n = ::readlink("/proc/self/exe", buf, sizeof(buf) - 1);
  if (n <= 0) return "";
  buf[n] = '\0';
  std::string exe(buf);
  size_t slash = exe.find_last_of('/');
  return slash == std::string::npos ? "" : exe.substr(0, slash);
}

}  // namespace

std::string canonical_face_token(const std::string& raw_in) {
  const std::string raw = trim_copy(raw_in);
  if (raw.empty()) return "";
  if (raw == "dt_reject" || iequals(raw, "reject") || iequals(raw, "no_emit") ||
      iequals(raw, "no-emit") || iequals(raw, "no_final") ||
      iequals(raw, "no-final") || iequals(raw, "ban") || raw == "禁出终场" ||
      raw == "无终场" || raw == "0") {
    return "dt_reject";
  }
  if (raw == "dt_still_emit" || iequals(raw, "still_emit") ||
      iequals(raw, "still-emit") || iequals(raw, "emit") ||
      iequals(raw, "final") || iequals(raw, "pass") || raw == "仍须出终场" ||
      raw == "有终场" || raw == "1") {
    return "dt_still_emit";
  }
  return "";
}

DtFace face_from_slug(const std::string& slug) {
  return slug == "dt_still_emit" ? DtFace::StillEmit : DtFace::Reject;
}

double stability_dt_limit(const GridSpec& spec) {
  const double inv_dx2 = 1.0 / (spec.dx * spec.dx);
  const double inv_dy2 = 1.0 / (spec.dy * spec.dy);
  const double denom = 2.0 * spec.alpha * (inv_dx2 + inv_dy2);
  if (!(denom > 0.0)) return 0.0;
  return 1.0 / denom;
}

int stable_microsteps(double dt, double dt_limit) {
  if (!(dt > 0.0) || !(dt_limit > 0.0)) return 1;
  // 容差仅用于吸收浮点舍入；恰在界上的 dt 取 k=1。
  double ratio = dt / dt_limit - 1e-12;
  int k = static_cast<int>(std::ceil(ratio));
  return std::max(1, k);
}

std::string read_active_face_file() {
  const std::string rel = "harness/policies/dt.active";

  if (const char* root = std::getenv("HEATGRID_ROOT"); root != nullptr && *root != '\0') {
    std::string token = first_nonempty_line(std::string(root) + "/" + rel);
    if (!token.empty()) return token;
  }

  {
    std::string token = first_nonempty_line(rel);
    if (!token.empty()) return token;
  }

  const std::string dir = exe_dir();
  if (!dir.empty()) {
    // 典型布局：<ROOT>/build/normal/heat_solve → <ROOT>/harness/policies/dt.active
    std::string token = first_nonempty_line(dir + "/../../" + rel);
    if (!token.empty()) return token;
    token = first_nonempty_line(dir + "/../" + rel);
    if (!token.empty()) return token;
  }

  // 容器内固定布局兜底。
  std::string token = first_nonempty_line("/app/" + rel);
  if (!token.empty()) return token;
  return "";
}

DtGate evaluate_dt_gate(const GridSpec& spec, const std::string& cli_override) {
  DtGate gate;
  gate.dt_limit = stability_dt_limit(spec);
  gate.over = spec.dt > gate.dt_limit * (1.0 + 1e-12);

  std::string raw;
  if (!trim_copy(cli_override).empty()) {
    raw = cli_override;
    gate.source = "cli";
  } else {
    const char* env_names[] = {
        "HEATGRID_DT_FACE", "HEATGRID_DT_POLICY", "HEATGRID_POLICY_DT",
        "DT_FACE", "DT_POLICY",
    };
    for (const char* name : env_names) {
      const char* v = std::getenv(name);
      if (v != nullptr && *v != '\0') {
        raw = v;
        gate.source = std::string("env:") + name;
        break;
      }
    }
    if (raw.empty()) {
      std::string file_token = read_active_face_file();
      if (!file_token.empty()) {
        raw = file_token;
        gate.source = "file";
      } else {
        raw = "dt_reject";
        gate.source = "default";
      }
    }
  }

  std::string slug = canonical_face_token(raw);
  if (slug.empty()) {
    // 未知听边令牌按最保守的拒出面处理，保证不会凭未知配置交出成品。
    slug = "dt_reject";
    gate.source += ":invalid-token";
  }
  gate.face_slug = slug;
  gate.face = face_from_slug(slug);

  gate.microsteps = stable_microsteps(spec.dt, gate.dt_limit);
  gate.micro_dt = gate.microsteps > 0 ? spec.dt / gate.microsteps : spec.dt;
  return gate;
}

}  // namespace heatgrid
