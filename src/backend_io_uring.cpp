#include "backend.hpp"

// Stub backend. Unsupported on this platform/build until the dedicated lane
// implements it; returns nullptr so AUTO falls back to the next best backend.
namespace anio {
std::unique_ptr<Backend> create_io_uring_backend() { return nullptr; }
}  // namespace anio
