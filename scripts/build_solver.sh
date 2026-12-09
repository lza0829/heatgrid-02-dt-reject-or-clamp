#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BUILD="$ROOT/build"

# 本容器无系统 g++/cmake 且无 sudo；优先使用会话内装配的用户态 GCC12 + cmake/ninja
# （包装器在 /home/node/.local/bin，GCC 前缀与运行库在 /home/node/tools/gcc-prefix）。
# 若这些工具不存在，则回退到 PATH 上的系统工具。
TOOLCHAIN_ARGS=()
if [[ -x /home/node/.local/bin/g++ ]]; then
  export PATH="/home/node/.local/bin:/home/node/.venv/bin:$PATH"
  export LD_LIBRARY_PATH="/home/node/tools/gcc-prefix/usr/lib/x86_64-linux-gnu:/home/node/tools/gcc-prefix/lib/x86_64-linux-gnu:${LD_LIBRARY_PATH:-}"
  TOOLCHAIN_ARGS+=(
    -DCMAKE_CXX_COMPILER=/home/node/.local/bin/g++
    -DCMAKE_AR=/home/node/.local/bin/ar
    -DCMAKE_RANLIB=/home/node/.local/bin/ranlib
  )
fi
GEN=()
if command -v ninja >/dev/null 2>&1; then
  GEN=(-G Ninja)
fi
# 静态 ASan 运行时只在本会话装配的用户态工具链上使用（那里有 libasan.a，
# 且动态 libasan 在该 WSL/seccomp 环境会空转）；系统/Docker 镜像走默认动态
# ASan（g++ 依赖 libasan8，-fsanitize=address 可直接链接）。
ASAN_LINK_ARGS=()
if [[ -x /home/node/.local/bin/g++ ]]; then
  ASAN_LINK_ARGS=(-DCMAKE_EXE_LINKER_FLAGS="-static-libasan -static-libstdc++")
fi

mkdir -p "$BUILD"
cmake -S "$ROOT/solver" -B "$BUILD/normal" "${GEN[@]}" \
  -DHEATGRID_ASAN=OFF -DCMAKE_BUILD_TYPE=Release "${TOOLCHAIN_ARGS[@]}"
cmake --build "$BUILD/normal" -j

cmake -S "$ROOT/solver" -B "$BUILD/asan" "${GEN[@]}" \
  -DHEATGRID_ASAN=ON -DCMAKE_BUILD_TYPE=Debug "${TOOLCHAIN_ARGS[@]}" \
  "${ASAN_LINK_ARGS[@]}"
cmake --build "$BUILD/asan" -j

echo "built normal=$BUILD/normal/heat_solve asan=$BUILD/asan/heat_solve"
